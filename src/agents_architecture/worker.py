from __future__ import annotations

import uuid
import time
from typing import Callable, Dict

from sqlalchemy.orm import sessionmaker, Session

from .db import create_db_sessionmaker, session_scope
from .services import BackgroundJobService, EventService, RetryableJobError, TerminalJobError


JobHandler = Callable[[dict, uuid.UUID], dict]


class JobWorker:
    def __init__(self, database_url: str, worker_id: str, handlers: Dict[str, JobHandler] | None = None) -> None:
        self.worker_id = worker_id
        self.session_factory = create_db_sessionmaker(database_url)
        self.handlers: Dict[str, JobHandler] = handlers or {}

    def run_once(self) -> bool:
        with session_scope(self.session_factory) as session:
            events = EventService(session)
            jobs = BackgroundJobService(session, events)
            jobs.heartbeat(worker_id=self.worker_id, status="running")
            job = jobs.claim_next(self.worker_id, lease_seconds=60)
            if job is None:
                return False

            try:
                handler = self.handlers.get(job.type)
                if handler is None:
                    raise TerminalJobError(f"no handler registered for job type '{job.type}'")

                output = handler(job.input or {}, job.job_id)
                jobs.complete(job_id=job.job_id, output=output)
            except RetryableJobError as exc:
                jobs.schedule_retry(job_id=job.job_id, error=exc.to_payload())
            except TerminalJobError as exc:
                jobs.fail(job_id=job.job_id, error=exc.to_payload())
            return True

    def run(self, poll_interval_seconds: float = 1.0, max_loops: int = 0) -> None:
        loops = 0
        while max_loops == 0 or loops < max_loops:
            worked = self.run_once()
            loops += 1
            if not worked:
                time.sleep(poll_interval_seconds)


def run_worker(database_url: str, worker_id: str, handlers: Dict[str, JobHandler] | None = None, poll_interval_seconds: float = 1.0) -> None:
    JobWorker(database_url=database_url, worker_id=worker_id, handlers=handlers).run(poll_interval_seconds=poll_interval_seconds)
