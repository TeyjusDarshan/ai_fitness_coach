"""The diet agent worker: a long-running loop (systemd diet-agent.service).

Every POLL_SECONDS it claims due clients from the debounce queue (as many as
it has free threads, MAX_WORKERS at most), runs each one's turn in a thread,
compacts her conversation when it's long, and always finishes her queue row.
A client's turns never overlap: the claim holds her row until finish().

    python -m diet_agent.runtime.worker            # run until stopped
    python -m diet_agent.runtime.worker --once     # one claim, wait, exit
    python -m diet_agent.runtime.worker --user-id X  # her turn now, no queue

Exits with DISABLED_EXIT_CODE unless DIET_AGENT_ENABLED is on (the unit's
RestartPreventExitStatus keeps systemd from restarting it then)."""
import argparse
import logging
import signal
import threading
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional

from diet_agent.contracts import ENQUEUE_ENV, flag
from diet_agent.runtime import queue

logger = logging.getLogger(__name__)

POLL_SECONDS = 10
MAX_WORKERS = 3
DISABLED_EXIT_CODE = 3


def process_user(user_id: str, deps: Any, hold_claim: bool = True) -> Optional[Dict[str, Any]]:
    """Her turn, then compaction, then finish (only when we hold her claim).
    Never raises."""
    from diet_agent.runtime.loop import run_for_user
    result = None
    try:
        try:
            result = run_for_user(user_id, deps)
        except Exception:
            logger.exception("Diet agent turn crashed for user_id=%s", user_id)
        try:
            deps.memory.maybe_compact(user_id)
        except Exception:
            logger.exception("Diet agent compaction failed for user_id=%s", user_id)
    finally:
        if hold_claim:
            try:
                queue.finish(deps.supabase, user_id)
            except Exception:
                logger.exception("Diet agent finish failed for user_id=%s", user_id)
    return result


class Worker:
    def __init__(self, deps: Any, max_workers: int = MAX_WORKERS):
        self.deps = deps
        self.max_workers = max_workers
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="diet-agent")
        self.running: Dict[str, Future] = {}
        self.stop = threading.Event()

    def tick(self) -> List[str]:
        """Claim as many clients as there are free threads and start them."""
        self.running = {user: future for user, future in self.running.items() if not future.done()}
        free = self.max_workers - len(self.running)
        if free <= 0:
            return []
        try:
            claimed = queue.claim(self.deps.supabase, free)
        except Exception:
            logger.exception("Diet agent claim failed")
            return []
        for user_id in claimed:
            logger.info("Diet agent claimed user_id=%s", user_id)
            self.running[user_id] = self.executor.submit(process_user, user_id, self.deps)
        return claimed

    def drain(self) -> None:
        wait(list(self.running.values()))
        self.running = {}

    def run(self, once: bool = False) -> None:
        try:
            while not self.stop.is_set():
                self.tick()
                if once:
                    break
                self.stop.wait(POLL_SECONDS)
        finally:
            # Let running turns finish (and release their claims) before exit.
            self.drain()
            self.executor.shutdown(wait=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="claim once, wait for those turns, exit")
    parser.add_argument("--user-id", help="run this client's turn now, without the queue")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not flag(ENQUEUE_ENV):
        logger.warning("Diet agent is off (%s is not set); exiting.", ENQUEUE_ENV)
        return DISABLED_EXIT_CODE

    from dotenv import load_dotenv
    load_dotenv()
    from diet_agent.runtime.loop import default_deps
    deps = default_deps()

    if args.user_id:
        logger.info("Running user_id=%s now, outside the queue (may overlap a queued turn).", args.user_id)
        result = process_user(args.user_id, deps, hold_claim=False)
        logger.info("Result: %s", None if result is None else {k: result.get(k) for k in ("run_id", "status", "error")})
        return 0

    worker = Worker(deps)

    def _stop(signum, _frame):
        logger.info("Diet agent worker got signal %s; finishing running turns.", signum)
        worker.stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info("Diet agent worker started (poll %ss, %s threads).", POLL_SECONDS, MAX_WORKERS)
    worker.run(once=args.once)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
