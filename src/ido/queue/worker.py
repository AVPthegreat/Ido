"""RQ worker entrypoint: `python -m ido.queue.worker`.

Queues come from IDO_WORKER_QUEUES (comma-separated, default "review").
Job handlers land in this package in Phase 1; the worker booting cleanly
against Redis is the Phase 0 goal.
"""

from __future__ import annotations

import redis as redis_lib
from rq import Worker

from ido.core.config import get_settings
from ido.core.logging import setup_logging


def main() -> None:
    setup_logging()
    settings = get_settings()
    queues = [queue.strip() for queue in settings.worker_queues.split(",") if queue.strip()]
    connection = redis_lib.Redis.from_url(settings.redis_url)
    worker = Worker(queues or ["review"], connection=connection, default_result_ttl=0)
    worker.work(with_scheduler=True)


if __name__ == "__main__":
    main()
