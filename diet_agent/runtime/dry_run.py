"""Try one diet agent turn on a real client without changing anything.

    .venv/bin/python -m diet_agent.runtime.dry_run --user-id <id> --text "2 idli, sambar saapten"
    .venv/bin/python -m diet_agent.runtime.dry_run --user-id <id> --text "naalaikku..." --text "lunch la rice" --voice

Several --text = several notes from her, in order (--voice marks them as
transcribed voice notes). Forces DIET_AGENT_MODE=shadow, reads her real
history, profile and food through a ReadOnlySupabase (every write is
captured and printed instead), uses a WhatsApp stub that refuses to send,
and prints the context, each tool step, the final text, the cost and the
captured writes. Real Claude calls are made (Sonnet for the turn, Haiku for
English copies); the only real writes are their ai_usage cost rows, tagged
`dry_run_`."""
import argparse
from datetime import timedelta
import json
import os
import sys
from typing import Any, Dict, List

os.environ["DIET_AGENT_MODE"] = "shadow"   # before anything reads it

from diet_agent.contracts import AgentContext, TurnInput  # noqa: E402
from diet_agent.runtime.readonly import ReadOnlySupabase  # noqa: E402


class RefusingWhatsApp:
    """Any send in a dry run is a bug: raise."""

    def __getattr__(self, name: str):
        def refuse(*args, **kwargs):
            raise RuntimeError(f"dry run: WhatsApp {name} refused")
        return refuse


class DryRunMemory:
    """The real memory store (on the read-only client), with a check that the
    dry run's fake messages made it into the context."""

    def __init__(self, inner: Any, fake_messages: List[Dict[str, Any]], before: str = ""):
        self._inner = inner
        self._fake = fake_messages
        self._before = before     # e.g. the 8 pm question, shown just before her notes

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def build_context(self, user_id, new_message_ids, mode, today) -> AgentContext:
        context = self._inner.build_context(user_id, new_message_ids, mode, today)
        if self._before and self._before not in context.text:
            line = f"[earlier] Us (event): {self._before}\n\n"
            marker = "## New messages"
            index = context.text.find(marker)
            context.text = (context.text[:index] + line + context.text[index:]) if index >= 0 else line + context.text
        missing = [m for m in self._fake if m["text"] not in context.text]
        if missing:
            lines = "\n".join(f"- [{m['kind']}] (id {m['id']}) {m['text']}" for m in missing)
            context.text = f"{context.text}\n\nNew messages (dry run):\n{lines}"
        return context


def _isolate(proxy: ReadOnlySupabase) -> None:
    """Make every Supabase client the code under test builds for itself the
    read-only one. ai_usage keeps its real client (cost rows are the only
    real writes)."""
    import supabase as supabase_pkg
    from ai_usage import recorder
    recorder._supabase()
    real_create = getattr(supabase_pkg, "_dry_run_real_create", supabase_pkg.create_client)
    supabase_pkg._dry_run_real_create = real_create

    def fake_create(*args, **kwargs):
        return proxy

    supabase_pkg.create_client = fake_create
    for module in list(sys.modules.values()):
        if module is not None and getattr(module, "create_client", None) in (real_create, supabase_pkg.create_client) and module is not recorder:
            setattr(module, "create_client", fake_create)


def _show(title: str, value: Any) -> None:
    print(f"\n=== {title} ===")
    print(value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=False, default=str))


def main(argv: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--text", action="append", required=True, help="one of her notes (repeatable)")
    parser.add_argument("--voice", action="store_true", help="mark the notes as voice-note transcripts")
    parser.add_argument("--after-plan-question", action="store_true",
                        help="put the 8 pm 'what will you eat tomorrow?' question just before her notes")
    parser.add_argument("--agent", choices=["logger", "planner", "both"],
                        help="skip the dispatcher and run these agents (default: the dispatcher decides)")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv()
    import anthropic
    from supabase import create_client

    from ai_usage import set_feature_prefix
    from ai_usage.prices import usd_inr_rate
    set_feature_prefix("dry_run_")

    proxy = ReadOnlySupabase(create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]))
    _isolate(proxy)   # before the parts are imported, so no client they build is real

    from diet.repository import DietRepository
    from diet.weight.repository import WeightRepository
    from diet_agent.memory import SupabaseMemoryStore
    from diet_agent.plans import SupabasePlanService
    from diet_agent.runtime.loop import TurnDeps, run_turn
    from diet_agent.tools import build_toolset
    _isolate(proxy)   # again, for modules those imports loaded

    kind = "voice" if args.voice else "text"
    fake = [
        proxy.table("conversation_messages").insert({
            "user_id": args.user_id, "direction": "in", "kind": kind, "text": text, "shadow": False,
        }).execute().data[0]
        for text in args.text
    ]
    ids = [row["id"] for row in fake]
    before = ""
    if args.after_plan_question:
        from diet_agent.plans.question_job import event_text
        from diet_agent.runtime.profile import load_profile, local_today
        before = event_text(local_today(load_profile(proxy, args.user_id)) + timedelta(days=1))
    deps = TurnDeps(
        supabase=proxy, memory=DryRunMemory(SupabaseMemoryStore(proxy), fake, before), plans=SupabasePlanService(proxy),
        diet_repo=DietRepository(proxy), weight_repo=WeightRepository(proxy), whatsapp=RefusingWhatsApp(),
        anthropic=anthropic.Anthropic(), toolset_factory=build_toolset,
    )
    turn = TurnInput(user_id=args.user_id, trigger="messages", message_ids=ids, turn_key=f"dry{max(ids)}")
    if args.agent:
        from diet_agent.runtime import loop
        forced = ["logger", "planner"] if args.agent == "both" else [args.agent]
        loop.dispatch = lambda *a, **k: (forced, "forced by --agent", {"usage": {}, "cost_usd": 0.0})
    result = run_turn(turn, deps)

    _show("Dispatcher", {"agents": result.get("agents"), "reason": result.get("reason")})
    rate = usd_inr_rate()
    for run in result.get("runs") or []:
        _show(f"{run['agent']}: first message", run.get("context_text") or "(none)")
        for number, step in enumerate(run.get("steps") or [], 1):
            flags = " [error]" if step.get("is_error") else ""
            flags += " [shadow]" if step.get("shadow") else ""
            _show(f"{run['agent']} step {number}: {step['tool']}{flags}",
                  {"input": step["input"], "output": step["output"]})
        _show(f"{run['agent']}: result", {
            "status": run["status"], "error": run["error"], "final_text (not sent)": run.get("final_text"),
            **run["usage"], "cost_usd": round(run["cost_usd"], 4), "cost_inr": round(run["cost_usd"] * rate, 2),
        })
    usage, usd = result.get("usage") or {}, result.get("cost_usd") or 0.0
    _show("Turn (dispatcher + agents; estimator calls are in ai_usage)", {
        "status": result.get("status"), "error": result.get("error"), **usage,
        "cost_usd": round(usd, 4), "cost_inr": round(usd * rate, 2),
    })
    _show(f"Captured writes ({len(proxy.writes)})", proxy.writes)
    return 0 if result.get("status") == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
