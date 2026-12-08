"""RQ worker entrypoint: `python -m ido.queue.worker`.

Queues come from IDO_WORKER_QUEUES (comma-separated, default "review,fix").
Proof jobs use their own queue (IDO_PROOF_QUEUE, default "proof"), served by
a separate worker started with IDO_WORKER_QUEUES=proof (docs/proof.md).

Every Ido worker (review or proof) also sweeps proof jobs that can no longer
finish (ido.proof.jobs.sweep_stale_proofs): when it starts and then every
IDO_PROOF_SWEEP_SECONDS, in RQ's maintenance step, between jobs, in the
parent process. A review worker only flips database state (it never calls
GitHub, so it stays free for reviews); a worker that serves the proof queue
also makes the GitHub edits ("did not finish" summary lines). With
IDO_PAUSED the sweep does nothing (the kill switch means zero posts).

A worker serving the proof queue also checks IDO_PROOF_DOCKER_RUNTIME in the
same step and stores the result in Redis (ido.proof.runtime_status).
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


def serves_proof_queue(worker: Worker, settings: Settings) -> bool:
    """True for a worker listening on the proof queue: only it makes the
    sweep's GitHub edits."""
    from ido.proof.jobs import proof_queue_name

    try:
        names = list(worker.queue_names())
    except Exception:  # noqa: BLE001 - not set up: act as a review worker
        return False
    return proof_queue_name(settings) in names


class IdoWorker(Worker):
    """An RQ worker whose periodic maintenance also sweeps stuck proof jobs.

    RQ runs maintenance on the first loop (worker start) and then every
    `maintenance_interval` seconds, between jobs."""

    def run_maintenance_tasks(self) -> None:
        super().run_maintenance_tasks()
        settings = get_settings()
        if not settings.proof_enabled:
            return
        if serves_proof_queue(self, settings):
            # only the proof worker has docker: it reports the runtime check
            # that /readyz and `ido check-config` show (they never run docker)
            from ido.proof.runtime_status import publish_runtime_check

            publish_runtime_check(settings, connection=self.connection)
        if settings.paused:
            return
        try:
            from ido.proof.jobs import sweep_now

            sweep_now(settings, edits=serves_proof_queue(self, settings))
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
