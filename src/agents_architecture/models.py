from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy import JSON
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    return datetime.utcnow()


class Base(DeclarativeBase):
    pass


class AgentTurn(Base):
    __tablename__ = "agent_turns"

    turn_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[str] = mapped_column(String(200), index=True)
    input_text: Mapped[str] = mapped_column(Text)
    normalized_command: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="created", index=True)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False)
    output_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    plan_items: Mapped[list["AgentPlanItem"]] = relationship(back_populates="turn", cascade="all, delete-orphan")
    events: Mapped[list["AgentEvent"]] = relationship(back_populates="turn", cascade="all, delete-orphan")
    jobs: Mapped[list["BackgroundJob"]] = relationship(back_populates="turn", cascade="all, delete-orphan")


class AgentPlanItem(Base):
    __tablename__ = "agent_plan_items"

    item_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_turns.turn_id"))
    step_index: Mapped[int] = mapped_column(default=0)
    tool_name: Mapped[str] = mapped_column(String(120))
    args: Mapped[dict] = mapped_column(JSON, default=dict)
    approval_mode: Mapped[str] = mapped_column(String(40), default="safe_readonly")
    status: Mapped[str] = mapped_column(String(40), default="created", index=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    turn: Mapped["AgentTurn"] = relationship(back_populates="plan_items")
    events: Mapped[list["AgentEvent"]] = relationship(back_populates="plan_item")
    jobs: Mapped[list["BackgroundJob"]] = relationship(back_populates="plan_item")


class AgentEvent(Base):
    __tablename__ = "agent_events"
    __table_args__ = (UniqueConstraint("turn_id", "event_seq", name="uq_agent_events_turn_seq"),)

    event_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_turns.turn_id"), index=True)
    item_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_plan_items.item_id"), nullable=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("background_jobs.job_id"), nullable=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String(80))
    event_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    turn: Mapped["AgentTurn"] = relationship(back_populates="events")
    plan_item: Mapped["AgentPlanItem | None"] = relationship(back_populates="events")
    job: Mapped["BackgroundJob | None"] = relationship(back_populates="events")


class ApprovalGrant(Base):
    __tablename__ = "approval_grants"

    grant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[str] = mapped_column(String(200), index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    tool_name: Mapped[str] = mapped_column(String(120), index=True)
    mode: Mapped[str] = mapped_column(String(40), index=True)
    scope: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class SessionContext(Base):
    __tablename__ = "session_contexts"

    session_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    active_turn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_turns.turn_id"), nullable=True, index=True)
    active_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("background_jobs.job_id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(40), default="idle", index=True)
    agent_profile: Mapped[str] = mapped_column(String(80), default="default")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_approval: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    event_cursor: Mapped[int] = mapped_column(default=0)
    context_version: Mapped[int] = mapped_column(default=1)
    last_user_message_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_agent_event_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    active_turn: Mapped["AgentTurn | None"] = relationship(foreign_keys=[active_turn_id])
    active_job: Mapped["BackgroundJob | None"] = relationship(foreign_keys=[active_job_id])


class ProjectContext(Base):
    __tablename__ = "project_contexts"

    project_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    active_operation_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    operation_lock: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    latest_output_file_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    settings: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="idle", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class BackgroundJob(Base):
    __tablename__ = "background_jobs"

    job_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_turns.turn_id"), index=True)
    item_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_plan_items.item_id"), nullable=True, index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    type: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(40), default="queued", index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    lease_owner: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    progress_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    input: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    output: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    turn: Mapped["AgentTurn"] = relationship(back_populates="jobs")
    plan_item: Mapped["AgentPlanItem | None"] = relationship(back_populates="jobs")
    events: Mapped[list["AgentEvent"]] = relationship(back_populates="job")


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    host: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="idle")
    active_jobs: Mapped[int] = mapped_column(default=0)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class EventCursor(Base):
    __tablename__ = "event_cursors"

    cursor_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[str] = mapped_column(String(200), index=True)
    turn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_turns.turn_id"), nullable=True, index=True)
    consumer_id: Mapped[str] = mapped_column(String(200), index=True)
    last_event_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


def to_dict(model: Any) -> dict:
    if hasattr(model, "__dict__"):
        return {k: v for k, v in model.__dict__.items() if not k.startswith("_")}
    return {}


__all__ = [
    "Base",
    "AgentTurn",
    "AgentPlanItem",
    "AgentEvent",
    "ApprovalGrant",
    "SessionContext",
    "ProjectContext",
    "BackgroundJob",
    "WorkerHeartbeat",
    "EventCursor",
    "to_dict",
]
