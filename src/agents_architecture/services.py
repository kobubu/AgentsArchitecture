from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Sequence

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import NoResultFound

from .models import (
    AgentEvent,
    AgentPlanItem,
    AgentTurn,
    ApprovalGrant,
    BackgroundJob,
    EventCursor,
    ProjectContext,
    SessionContext,
)
from .payload_policy import DurablePayloadPolicy, sanitize_payload


def now_utc() -> datetime:
    return datetime.utcnow()


class ApprovalScopeMismatch(Exception):
    """Сигнализирует, что существующие grants по скоупу слишком узкие для запроса."""


class ProjectBusy(Exception):
    """Сигнализирует, что проект уже выполняет несовместимую операцию."""


class RetryableJobError(Exception):
    """Класс ошибки, после которой retry допустим."""

    def __init__(self, message: str, *, retry_reason: str = "retryable", payload: dict | None = None) -> None:
        super().__init__(message)
        self.retry_reason = retry_reason
        self.payload = payload or {}

    def to_payload(self) -> dict:
        return {"type": "retryable", "reason": self.retry_reason, "message": str(self)}


class TerminalJobError(Exception):
    """Класс ошибки, после которой retry не выполняется."""

    def __init__(self, message: str, *, payload: dict | None = None) -> None:
        super().__init__(message)
        self.payload = payload or {}

    def to_payload(self) -> dict:
        return {"type": "terminal", "message": str(self), "details": self.payload}


def _scope_includes(required: dict, available: dict) -> bool:
    for key, required_value in (required or {}).items():
        if key not in available:
            return False
        if available[key] != required_value:
            return False
    return True


class EventService:
    def __init__(self, db: Session, policy: DurablePayloadPolicy = DurablePayloadPolicy()) -> None:
        self.db = db
        self.policy = policy

    def write(
        self,
        turn_id: uuid.UUID,
        event_type: str,
        status: str | None = None,
        item_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        payload: dict | None = None,
    ) -> AgentEvent:
        max_seq = self.db.execute(
            select(AgentEvent.event_seq).where(AgentEvent.turn_id == turn_id).order_by(AgentEvent.event_seq.desc()).limit(1)
        ).scalar_one_or_none()
        next_seq = int(max_seq or 0) + 1

        event = AgentEvent(
            turn_id=turn_id,
            item_id=item_id,
            job_id=job_id,
            project_id=project_id,
            event_type=event_type,
            event_seq=next_seq,
            status=status,
            payload=sanitize_payload(payload, policy=self.policy),
        )
        self.db.add(event)
        self.db.flush()
        return event

    def list_after(self, turn_id: uuid.UUID, after_seq: int) -> list[AgentEvent]:
        return list(
            self.db.execute(
                select(AgentEvent)
                .where(and_(AgentEvent.turn_id == turn_id, AgentEvent.event_seq > after_seq))
                .order_by(AgentEvent.event_seq.asc())
            ).scalars()
        )


class TurnService:
    def __init__(self, db: Session, events: EventService) -> None:
        self.db = db
        self.events = events

    def create_turn(
        self,
        session_id: str,
        input_text: str,
        idempotency_key: str | None = None,
        normalized_command: dict | None = None,
        needs_confirmation: bool = False,
    ) -> AgentTurn:
        if idempotency_key:
            active = self.db.execute(
                select(AgentTurn).where(
                    AgentTurn.session_id == session_id,
                    AgentTurn.idempotency_key == idempotency_key,
                    AgentTurn.status.in_(["created", "running", "awaiting_approval", "queued"]),
                )
            ).scalars().first()
            if active:
                return active

        turn = AgentTurn(
            session_id=session_id,
            input_text=input_text,
            normalized_command=normalized_command,
            needs_confirmation=needs_confirmation,
            idempotency_key=idempotency_key,
            status="created",
        )
        self.db.add(turn)
        self.db.flush()

        self.events.write(turn.turn_id, event_type="turn_created", status="created", payload={"input_text": input_text})
        return turn

    def add_plan_item(
        self,
        turn_id: uuid.UUID,
        step_index: int,
        tool_name: str,
        args: dict | None = None,
        approval_mode: str = "safe_readonly",
    ) -> AgentPlanItem:
        item = AgentPlanItem(
            turn_id=turn_id,
            step_index=step_index,
            tool_name=tool_name,
            args=args or {},
            approval_mode=approval_mode,
            status="created",
        )
        self.db.add(item)
        self.db.flush()
        self.events.write(
            turn_id=turn_id,
            item_id=item.item_id,
            event_type="plan_item_created",
            status="created",
            payload={"step_index": step_index, "tool_name": tool_name},
        )
        return item

    def set_turn_status(self, turn_id: uuid.UUID, status: str, output_text: str | None = None, error: str | None = None) -> AgentTurn:
        turn = self.db.execute(select(AgentTurn).where(AgentTurn.turn_id == turn_id)).scalar_one()
        turn.status = status
        if output_text is not None:
            turn.output_text = output_text
        if error is not None:
            turn.error = error
        self.db.flush()
        self.events.write(turn_id=turn_id, event_type=f"turn_{status}", status=status, payload={"output": output_text})
        return turn

    def set_plan_item_status(self, item_id: uuid.UUID, status: str, result: dict | None = None, error: str | None = None) -> AgentPlanItem:
        item = self.db.execute(select(AgentPlanItem).where(AgentPlanItem.item_id == item_id)).scalar_one()
        item.status = status
        if result is not None:
            item.result = result
        if error is not None:
            item.error = error
        self.db.flush()
        self.events.write(
            turn_id=item.turn_id,
            item_id=item_id,
            event_type=f"plan_item_{status}",
            status=status,
            payload={"result": result, "error": error},
        )
        return item


class ApprovalService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def has_grant(
        self,
        session_id: str,
        tool_name: str,
        mode: str,
        project_id: uuid.UUID | None,
        scope: dict | None = None,
    ) -> bool:
        now = now_utc()
        grants = self.db.execute(
            select(ApprovalGrant)
            .where(
                ApprovalGrant.session_id == session_id,
                ApprovalGrant.tool_name == tool_name,
                ApprovalGrant.mode == mode,
                or_(ApprovalGrant.project_id.is_(None), ApprovalGrant.project_id == project_id),
                or_(ApprovalGrant.expires_at.is_(None), ApprovalGrant.expires_at >= now),
            )
            .scalars()
            .all()
        ).all()

        for grant in grants:
            if _scope_includes(scope or {}, grant.scope):
                return True
        return False

    def create_grant(
        self,
        session_id: str,
        project_id: uuid.UUID | None,
        tool_name: str,
        mode: str,
        scope: dict | None = None,
        reason: str | None = None,
        expires_in_minutes: int | None = None,
    ) -> ApprovalGrant:
        expires_at = now_utc() + timedelta(minutes=expires_in_minutes) if expires_in_minutes else None
        grant = ApprovalGrant(
            session_id=session_id,
            project_id=project_id,
            tool_name=tool_name,
            mode=mode,
            scope=scope or {},
            reason=reason,
            expires_at=expires_at,
        )
        self.db.add(grant)
        self.db.flush()
        return grant

    def require_or_raise(self, *args, **kwargs) -> None:
        if not self.has_grant(*args, **kwargs):
            raise ApprovalScopeMismatch("No valid approval grant found")


class SessionService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_or_create(self, session_id: str, user_id: uuid.UUID | None = None) -> SessionContext:
        context = self.db.get(SessionContext, session_id)
        if context is None:
            context = SessionContext(session_id=session_id, user_id=user_id)
            self.db.add(context)
            self.db.flush()
        return context

    def set_active_turn(self, session_id: str, turn_id: uuid.UUID | None) -> SessionContext:
        context = self.get_or_create(session_id)
        context.active_turn_id = turn_id
        context.last_user_message_at = now_utc()
        context.status = "running"
        self.db.flush()
        return context

    def set_last_event_seq(self, session_id: str, turn_id: uuid.UUID, last_seq: int) -> None:
        context = self.get_or_create(session_id)
        context.active_turn_id = turn_id
        context.event_cursor = last_seq
        context.last_agent_event_at = now_utc()
        self.db.flush()

    def set_pending_approval(self, session_id: str, pending_approval: dict | None) -> SessionContext:
        context = self.get_or_create(session_id)
        context.pending_approval = pending_approval
        self.db.flush()
        return context

    def status(self, session_id: str) -> SessionContext:
        return self.get_or_create(session_id)


class ProjectService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def try_start_operation(self, project_id: uuid.UUID, operation_id: uuid.UUID, operation_name: str) -> ProjectContext:
        ctx = self.db.get(ProjectContext, project_id)
        if ctx is None:
            ctx = ProjectContext(project_id=project_id)
            self.db.add(ctx)
            self.db.flush()

        if ctx.status == "processing" and ctx.active_operation_id != operation_id:
            active = ctx.operation_lock or {}
            raise ProjectBusy(f"Project is already processing {active.get('type')}")

        ctx.active_operation_id = operation_id
        ctx.status = "processing"
        ctx.operation_lock = {"type": operation_name, "operation_id": str(operation_id), "started_at": now_utc().isoformat()}
        self.db.flush()
        return ctx

    def release_operation(self, project_id: uuid.UUID, operation_id: uuid.UUID) -> ProjectContext:
        ctx = self.db.get(ProjectContext, project_id)
        if ctx is None:
            raise NoResultFound()
        if ctx.active_operation_id == operation_id:
            ctx.active_operation_id = None
            ctx.operation_lock = None
            ctx.status = "idle"
            self.db.flush()
        return ctx


class BackgroundJobService:
    def __init__(self, db: Session, events: EventService) -> None:
        self.db = db
        self.events = events

    def enqueue(self, turn_id: uuid.UUID, type: str, input_payload: dict | None, project_id: uuid.UUID | None = None, item_id: uuid.UUID | None = None, max_attempts: int = 3) -> BackgroundJob:
        job = BackgroundJob(
            turn_id=turn_id,
            item_id=item_id,
            project_id=project_id,
            type=type,
            status="queued",
            max_attempts=max_attempts,
            input=sanitize_payload(input_payload),
        )
        self.db.add(job)
        self.db.flush()
        self.events.write(turn_id=turn_id, item_id=item_id, job_id=job.job_id, event_type="job_enqueued", status="queued", project_id=project_id, payload={"type": type, "job_id": str(job.job_id)})
        return job

    def claim_next(self, worker_id: str, lease_seconds: int = 60) -> BackgroundJob | None:
        now = now_utc()
        lease_deadline = now + timedelta(seconds=lease_seconds)

        jobs = self.db.execute(
            select(BackgroundJob)
            .where(
                BackgroundJob.status == "queued",
                or_(BackgroundJob.next_attempt_at.is_(None), BackgroundJob.next_attempt_at <= now),
            )
            .order_by(BackgroundJob.created_at.asc())
        ).scalars().all()

        candidate: BackgroundJob | None = None
        for job in jobs:
            if job.lease_expires_at is None or job.lease_expires_at <= now:
                candidate = job
                break

        if candidate is None:
            return None

        candidate.status = "running"
        candidate.lease_owner = worker_id
        candidate.lease_expires_at = lease_deadline
        candidate.attempt += 1
        self.db.flush()
        return candidate

    def complete(self, job_id: uuid.UUID, output: dict | None = None) -> BackgroundJob:
        job = self.db.execute(select(BackgroundJob).where(BackgroundJob.job_id == job_id)).scalar_one()
        job.status = "completed"
        job.output = output
        job.error = None
        job.updated_at = now_utc()
        self.db.flush()
        self.events.write(
            turn_id=job.turn_id,
            item_id=job.item_id,
            job_id=job.job_id,
            project_id=job.project_id,
            event_type="job_completed",
            status="completed",
            payload={"job_id": str(job.job_id), "output": output},
        )
        return job

    def fail(self, job_id: uuid.UUID, error: dict | str) -> BackgroundJob:
        job = self.db.execute(select(BackgroundJob).where(BackgroundJob.job_id == job_id)).scalar_one()
        job.status = "failed"
        job.error = {"error": error} if isinstance(error, str) else error
        job.output = None
        job.updated_at = now_utc()
        self.db.flush()
        self.events.write(
            turn_id=job.turn_id,
            item_id=job.item_id,
            job_id=job.job_id,
            project_id=job.project_id,
            event_type="job_failed",
            status="failed",
            payload={"error": job.error},
        )
        return job

    def schedule_retry(self, job_id: uuid.UUID, error: dict | str, base_delay_seconds: int = 30) -> BackgroundJob:
        job = self.db.execute(select(BackgroundJob).where(BackgroundJob.job_id == job_id)).scalar_one()
        if job.attempt >= job.max_attempts:
            return self.fail(job_id=job_id, error=error)

        delay = base_delay_seconds * (2 ** max(job.attempt - 1, 0))
        job.status = "queued"
        job.error = {"error": error} if isinstance(error, str) else error
        job.next_attempt_at = now_utc() + timedelta(seconds=delay)
        job.lease_owner = None
        job.lease_expires_at = None
        job.updated_at = now_utc()
        self.db.flush()
        self.events.write(
            turn_id=job.turn_id,
            item_id=job.item_id,
            job_id=job.job_id,
            project_id=job.project_id,
            event_type="job_retry_scheduled",
            status="queued",
            payload={"attempt": job.attempt, "next_attempt_at": job.next_attempt_at.isoformat()},
        )
        return job

    def heartbeat(self, worker_id: str, status: str = "running", active_jobs: int = 0, host: str | None = None):
        from .models import WorkerHeartbeat

        hb = self.db.get(WorkerHeartbeat, worker_id)
        if hb is None:
            hb = WorkerHeartbeat(worker_id=worker_id, status=status, active_jobs=active_jobs, host=host, last_heartbeat_at=now_utc())
            self.db.add(hb)
        else:
            hb.status = status
            hb.active_jobs = active_jobs
            hb.host = host
            hb.last_heartbeat_at = now_utc()
        self.db.flush()
        return hb


@dataclass
class EventCursorService:
    db: Session
    session_id: str

    def create_or_advance(self, turn_id: uuid.UUID, consumer_id: str, last_event_seq: int) -> EventCursor:
        cursor = self.db.execute(
            select(EventCursor).where(
                EventCursor.session_id == self.session_id,
                EventCursor.turn_id == turn_id,
                EventCursor.consumer_id == consumer_id,
            )
        ).scalars().first()

        if cursor is None:
            cursor = EventCursor(
                session_id=self.session_id,
                turn_id=turn_id,
                consumer_id=consumer_id,
                last_event_seq=last_event_seq,
            )
            self.db.add(cursor)
        else:
            cursor.last_event_seq = max(cursor.last_event_seq, last_event_seq)
        self.db.flush()
        return cursor

