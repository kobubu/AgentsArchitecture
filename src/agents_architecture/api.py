from __future__ import annotations

import uuid
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from .db import create_db_sessionmaker, session_scope
from .models import BackgroundJob, SessionContext
from .services import (
    ApprovalService,
    BackgroundJobService,
    EventService,
    EventCursorService,
    SessionService,
    TurnService,
)


def run() -> None:
    import uvicorn

    uvicorn.run("agents_architecture.api:app", host="0.0.0.0", port=8000)


app = FastAPI(title="AgentsArchitecture")
SessionFactory = create_db_sessionmaker()


class SessionCreateRequest(BaseModel):
    session_id: str
    user_id: str | None = None


class TurnCreateRequest(BaseModel):
    session_id: str
    input_text: str
    project_id: str | None = None
    idempotency_key: str | None = None
    normalized_command: dict[str, Any] | None = None


class TurnCreateResponse(BaseModel):
    turn_id: str
    status: str


class EventResponse(BaseModel):
    event_id: str
    event_type: str
    event_seq: int
    status: str | None
    payload: dict


class ApprovalCreateRequest(BaseModel):
    session_id: str
    project_id: str | None = None
    tool_name: str
    mode: str
    scope: dict[str, Any] | None = None
    reason: str | None = None
    expires_in_minutes: int | None = None


class JobCreateRequest(BaseModel):
    turn_id: str
    type: str
    project_id: str | None = None
    item_id: str | None = None
    input: dict[str, Any] | None = None


def get_db():
    with session_scope(SessionFactory) as session:
        yield session


@app.post("/sessions")
def create_session(payload: SessionCreateRequest, db=Depends(get_db)):
    service = SessionService(db)
    context = service.get_or_create(session_id=payload.session_id, user_id=uuid.UUID(payload.user_id) if payload.user_id else None)
    return {"session_id": context.session_id, "status": context.status}


@app.get("/sessions/{session_id}")
def get_session(session_id: str, db=Depends(get_db)):
    context = SessionService(db).status(session_id)
    if context is None:
        raise HTTPException(status_code=404, detail="session not found")
    return {
        "session_id": context.session_id,
        "status": context.status,
        "agent_profile": context.agent_profile,
        "active_turn_id": str(context.active_turn_id) if context.active_turn_id else None,
        "active_job_id": str(context.active_job_id) if context.active_job_id else None,
        "event_cursor": context.event_cursor,
    }


@app.post("/turns", response_model=TurnCreateResponse)
def create_turn(payload: TurnCreateRequest, db=Depends(get_db)):
    events = EventService(db)
    turn_service = TurnService(db, events)
    session_service = SessionService(db)

    turn = turn_service.create_turn(
        session_id=payload.session_id,
        input_text=payload.input_text,
        idempotency_key=payload.idempotency_key,
        normalized_command=payload.normalized_command,
    )
    session_service.set_active_turn(session_id=payload.session_id, turn_id=turn.turn_id)
    turn_service.add_plan_item(turn_id=turn.turn_id, step_index=0, tool_name="echo_input", args={"input": payload.input_text})
    return TurnCreateResponse(turn_id=str(turn.turn_id), status=turn.status)


@app.post("/approvals")
def create_approval(payload: ApprovalCreateRequest, db=Depends(get_db)):
    grant = ApprovalService(db).create_grant(
        session_id=payload.session_id,
        project_id=uuid.UUID(payload.project_id) if payload.project_id else None,
        tool_name=payload.tool_name,
        mode=payload.mode,
        scope=payload.scope or {},
        reason=payload.reason,
        expires_in_minutes=payload.expires_in_minutes,
    )
    return {
        "grant_id": str(grant.grant_id),
        "session_id": grant.session_id,
        "tool_name": grant.tool_name,
        "mode": grant.mode,
        "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
    }


@app.get("/turns/{turn_id}/events")
def get_events(turn_id: str, after: int = Query(default=0, ge=0), db=Depends(get_db)):
    events = EventService(db).list_after(uuid.UUID(turn_id), after_seq=after)
    return [
        {
            "event_id": str(event.event_id),
            "event_type": event.event_type,
            "event_seq": event.event_seq,
            "status": event.status,
            "payload": event.payload,
            "created_at": event.created_at.isoformat(),
        }
        for event in events
    ]


@app.post("/turns/{turn_id}/cursor")
def update_cursor(
    turn_id: str,
    session_id: str,
    consumer_id: str = Query(...),
    last_event_seq: int = Query(..., ge=0),
    db=Depends(get_db),
):
    context = db.get(SessionContext, session_id)
    if context is None:
        raise HTTPException(status_code=404, detail="turn not found")

    cursor = EventCursorService(db=db, session_id=session_id).create_or_advance(
        turn_id=uuid.UUID(turn_id),
        consumer_id=consumer_id,
        last_event_seq=last_event_seq,
    )
    return {
        "cursor_id": str(cursor.cursor_id),
        "session_id": cursor.session_id,
        "turn_id": str(cursor.turn_id),
        "last_event_seq": cursor.last_event_seq,
    }


@app.post("/jobs")
def create_job(payload: JobCreateRequest, db=Depends(get_db)):
    events = EventService(db)
    jobs = BackgroundJobService(db, events)
    project_id = uuid.UUID(payload.project_id) if payload.project_id else None
    item_id = uuid.UUID(payload.item_id) if payload.item_id else None
    job = jobs.enqueue(
        turn_id=uuid.UUID(payload.turn_id),
        type=payload.type,
        input_payload=payload.input,
        project_id=project_id,
        item_id=item_id,
    )
    return {"job_id": str(job.job_id), "status": job.status}


@app.get("/jobs/{job_id}", response_model=dict[str, Any])
def get_job(job_id: str, db=Depends(get_db)):
    job = db.get(BackgroundJob, uuid.UUID(job_id))
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return {
        "job_id": str(job.job_id),
        "turn_id": str(job.turn_id),
        "type": job.type,
        "status": job.status,
        "attempt": job.attempt,
        "max_attempts": job.max_attempts,
        "next_attempt_at": job.next_attempt_at.isoformat() if job.next_attempt_at else None,
        "output": job.output,
        "error": job.error,
    }


@app.get("/health")
def health():
    return {"status": "ok"}
