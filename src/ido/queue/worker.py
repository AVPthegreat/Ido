"""RQ worker entrypoint: `python -m ido.queue.worker`.

Queues come from IDO_WORKER_QUEUES (comma-separated, default "review,fix").
Proof jobs use their own queue (IDO_PROOF_QUEUE, default "proof"), served by
a separate worker started with IDO_WORKER_QUEUES=proof (docs/proof.md).

Every Ido worker (review or proof) also sweeps proof jobs that can no longer
finish (ido.proof.jobs.sweep_stale_proofs): when it starts and then every
IDO_PROOF_SWEEP_SECONDS, in RQ's maintenance step, between jobs, in the
parent process. A review worker sweeps too, so a "queued" proof with no proof
worker is still closed.
"""

from __future__ import annotations

import logging

import redis as redis_lib
from rq import Worker

from ido.core.config import Settings, get_settings
from ido.core.logging import setup_logging

logger = logging.getLogger("ido.queue.worker")

MIN_SWEEP_SECONDS = 60


def sweep_interval(settings: Settings) -> int:
    return max(MIN_SWEEP_SECONDS, int(settings.proof_sweep_seconds))


class IdoWorker(Worker):
    """An RQ worker whose periodic maintenance also sweeps stuck proof jobs.

    RQ runs maintenance on the first loop (worker start) and then every
    `maintenance_interval` seconds, between jobs."""

    def run_maintenance_tasks(self) -> None:
        super().run_maintenance_tasks()
        settings = get_settings()
        if not settings.proof_enabled:
            return
        try:
            from ido.proof.jobs import sweep_now

            sweep_now(settings)
        except Exception:  # a sweep problem never stops the worker
            logger.exception("proof sweep failed")


def main() -> None:
    setup_logging()
    settings = get_settings()
    queues = [queue.strip() for queue in settings.worker_queues.split(",") if queue.strip()]
    connection = redis_lib.Redis.from_url(settings.redis_url)
    worker = IdoWorker(
        queues or ["review"],
        connection=connection,
        default_result_ttl=0,
        maintenance_interval=sweep_interval(settings),
    )
    worker.work(with_scheduler=True)


if __name__ == "__main__":
    main()
