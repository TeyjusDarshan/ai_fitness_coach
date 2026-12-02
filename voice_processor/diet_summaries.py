"""The diet summaries timer, run every 15 minutes on the VM
(voice_processor/deploy/diet-summaries.*):

    python -m voice_processor.diet_summaries --due

- **Daily** (voice_processor/diet_daily.py): at 22:00 her time, one text
  with the day's food against her targets.
- **Weekly** (voice_processor/diet_weekly.py): Sunday 20:00 her time, after
  the weight week closed at 19:00, a voice note on her weight and her food.

Both only while her WhatsApp 24-hour window is open. Options: --dry-run
(print decisions; nothing stored or sent), --user-id (one client),
--daily / --weekly (run that job for everyone now, regardless of the time),
--preview (the weekly note's script from Sonnet, printed: ignores time and
window, no voice note, nothing stored or sent; recorded as dry_run_ spend),
--week YYYY-MM-DD (any day of the week to use with --weekly / --preview;
default the current week).
"""
import argparse
import logging
from datetime import date
from typing import Dict, Optional

from voice_processor import diet_daily, diet_weekly

logger = logging.getLogger(__name__)


def run(due: bool = True, daily: bool = False, weekly: bool = False, dry_run: bool = False,
        user_id: Optional[str] = None, preview: bool = False,
        week: Optional[date] = None) -> Dict[str, Dict[str, int]]:
    """With `due`, each job decides by each client's local time; `daily` /
    `weekly` force that job now."""
    results: Dict[str, Dict[str, int]] = {}
    if preview:
        return {"weekly": diet_weekly.run(preview=True, user_id=user_id, week=week)}
    if due or daily:
        try:
            results["daily"] = diet_daily.run(force=daily, dry_run=dry_run, user_id=user_id)
        except Exception:
            logger.exception("Daily diet summaries failed")
    if due or weekly:
        try:
            results["weekly"] = diet_weekly.run(force=weekly, dry_run=dry_run, user_id=user_id, week=week)
        except Exception:
            logger.exception("Weekly diet notes failed")
    return results


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Daily food texts and weekly diet voice notes.")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--due", action="store_true", help="what's due by each client's local time (the timer)")
    which.add_argument("--daily", action="store_true", help="the daily text for everyone, now")
    which.add_argument("--weekly", action="store_true", help="the weekly note for everyone, now")
    which.add_argument("--preview", action="store_true", help="print the weekly script from Sonnet; nothing stored or sent")
    parser.add_argument("--dry-run", action="store_true", help="print decisions; store and send nothing")
    parser.add_argument("--user-id", help="only this client")
    parser.add_argument("--week", type=date.fromisoformat, help="a day of the week for --weekly / --preview")
    args = parser.parse_args()
    print(run(due=args.due, daily=args.daily, weekly=args.weekly, dry_run=args.dry_run, user_id=args.user_id,
              preview=args.preview, week=args.week))


if __name__ == "__main__":
    main()
