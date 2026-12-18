from __future__ import annotations

import logging
import signal
import time

from app.config import get_settings
from app.database import init_db
from app.services.queue_worker import BackgroundWorkerPool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [worker] %(message)s")
logger = logging.getLogger(__name__)


def main() -> None:
    """Standalone worker process entrypoint (used with docker-compose or multi-node deployments)."""
    settings = get_settings()
    init_db()
    pool = BackgroundWorkerPool(concurrency=settings.worker_concurrency, poll_when_idle=True)
    pool.start()
    logger.info("Standalone Practice Desk worker running (concurrency=%d)", settings.worker_concurrency)

    stop = False

    def _sig(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    try:
        while not stop:
            time.sleep(0.5)
    finally:
        pool.stop()
        logger.info("Standalone worker exited cleanly")


if __name__ == "__main__":
    main()
