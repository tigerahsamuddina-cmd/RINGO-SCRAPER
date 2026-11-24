from __future__ import annotations

import argparse
import logging

from app.core.config import settings
from app.services.apify_execution import run_worker_forever, run_worker_once


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RINGO's separately deployed, budget-gated Apify Actor worker."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one monitoring/dispatch cycle and exit.",
    )
    parser.add_argument(
        "--poll-seconds",
        type=int,
        default=settings.apify_worker_poll_seconds,
        help="Polling interval for continuous mode (5-60 seconds).",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if args.once:
        result = run_worker_once()
        logging.getLogger("ringo.apify.worker").info("Worker cycle result: %s", result)
        return
    run_worker_forever(args.poll_seconds)


if __name__ == "__main__":
    main()
