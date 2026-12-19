from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import auth, models
from .clock import ClockError, advance_session, command_clock
from .config import get_settings
from .dataset_import import (
    DatasetImportError,
    import_rows,
    import_tick_rows,
    latest_dataset,
    parse_csv_text,
    parse_tick_csv_text,
)
from .db import get_db
from .execution import OrderError, cancel_order, close_position, modify_position, place_order, snapshot_account
from .market_data import TIMEFRAME_SECONDS
from .risk import RiskBlocked, create_default_rules
from .serializers import (
    clock_event_view,
    instrument_view,
    order_view,
    position_view,
    session_state,
    session_summary,
)
from .timeframes import TimeframeError, aggregate_rows, validate_target_timeframe
from .timeutil import as_utc, iso, utcnow
from .valuation import account_metrics, released_tick_cutoff

router = APIRouter()


class DevLoginRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=80)


class SessionCreateRequest(BaseModel):
    instrument_key: str = "eurusd"
    starting_balance: float = Field(default=10000.0, ge=1000.0, le=1_000_000.0)


class ClockRequest(BaseModel):
    action: str
    rate: float | None = None
    request_id: str | None = Field(default=None, max_length=96)
    reason: str | None = Field(default=None, max_length=255)


class OrderRequest(BaseModel):
    side: str
    order_type: str = "market"
    volume: float
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    trailing_stop: float | None = None
    idempotency_key: str | None = Field(default=None, max_length=96)


class ModifyPositionRequest(BaseModel):
    stop_loss: float | None = None
    take_profit: float | None = None
    trailing_stop: float | None = None
    stop_loss_provided: bool = True


class ClosePositionRequest(BaseModel):
    volume: float | None = None


class AdminDatasetImportRequest(BaseModel):
    instrument_key: str
    timeframe: str = "M1"
    version: str
    source_type: str = "imported"
    source_label: str
    csv_text: str
    checksum: str | None = None
    provider_category: str | None = None
    licence_reference: str | None = None
    permitted_usage: str | None = None
    retention_classification: str | None = None


class AdminTickImportRequest(BaseModel):
    instrument_key: str
    timeframe: str = "M1"
    version: str
    csv_text: str
    checksum: str | None = None


class CreateClassRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class AddClassMemberRequest(BaseModel):
    user_id: str | None = None
    email: str | None = None
    role: str = "student"


class CreateAssignmentRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    instrument_key: str = "eurusd"
    version: str | None = None
    rules: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    simulation_settings: dict[str, Any] = Field(default_factory=dict)
    grading_policy: dict[str, Any] = Field(default_factory=dict)
    due_at: str | None = None
    is_template: bool = False


class UpdateAssignmentRequest(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    rules: dict[str, Any] | None = None
    constraints: dict[str, Any] | None = None
    simulation_settings: dict[str, Any] | None = None
    grading_policy: dict[str, Any] | None = None
    due_at: str | None = None


class ManualGradeRequest(BaseModel):
    manual_score: float
    feedback: str | None = Field(default=None, max_length=4000)


class JournalEntryRequest(BaseModel):
    entry_type: str = "note"
    content: str = Field(min_length=1, max_length=8000)


def _session_for(db: Session, session_id: str, user: models.SimUser) -> models.SimSession:
    session = db.get(models.SimSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Session not found.")
    return session


def _account_for(db: Session, session_id: str) -> models.SimAccount:
    account = db.scalar(select(models.SimAccount).where(models.SimAccount.session_id == session_id))
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return account


@router.get("/api/health")
def health() -> dict:
    settings = get_settings()
    return {"status": "ok", "service": "tradelens-simulator", "environment": settings.environment}


@router.get("/api/auth/config")
def auth_config(db: Session = Depends(get_db)) -> dict:
    settings = get_settings()
    datasets = []
    instruments = list(
        db.scalars(
            select(models.SimInstrument)
            .where(models.SimInstrument.active.is_(True))
            .order_by(models.SimInstrument.display_name.asc())
        )
    )
    for instrument in instruments:
        dataset = latest_dataset(db, instrument.id)
        if dataset is None:
            continue
        datasets.append(
            {
                "instrument_key": instrument.source_key,
                "display_name": instrument.display_name,
                "timeframe": dataset.timeframe,
                "version": dataset.version,
                "source_type": dataset.source_type,
                "source_label": dataset.source_label,
                "provider_category": dataset.provider_category,
                "licence_reference": dataset.licence_reference,
                "permitted_usage": dataset.permitted_usage,
                "retention_classification": dataset.retention_classification,
            }
        )
    return {
        "app_name": settings.app_name,
        "dev_auth": settings.demo_login_enabled,
        "sso_enabled": settings.sso_configured,
        "datasets": datasets,
    }


@router.post("/api/auth/dev-login")
def dev_login(payload: DevLoginRequest, response: Response, db: Session = Depends(get_db)) -> dict:
    user, raw = auth.dev_login(db, display_name=payload.display_name)
    auth.set_session_cookie(response, raw)
    return {"ok": True, "user": {"id": user.id, "display_name": user.display_name}}


@router.get("/api/auth/sso/start")
def sso_start() -> RedirectResponse:
    settings = get_settings()
    if not settings.sso_configured:
        raise HTTPException(status_code=404, detail="TradeLens SSO is disabled.")
    state = secrets.token_urlsafe(24)
    parts = urlsplit(settings.sso_authorize_url)
    query = dict(parse_qsl(parts.query))
    query.update({"return_to": settings.sso_callback_url, "state": state})
    url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        "sim_sso_state",
        state,
        max_age=300,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/auth/sso",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/api/auth/sso/callback")
def sso_callback(
    request: Request,
    assertion: str = Form(...),
    state: str = Form(...),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if not settings.sso_configured:
        raise HTTPException(status_code=404, detail="TradeLens SSO is disabled.")
    expected_state = request.cookies.get("sim_sso_state")
    if not expected_state or not secrets.compare_digest(expected_state, state):
        raise HTTPException(status_code=400, detail="SSO state check failed. Start sign-in again.")
    user, raw = auth.redeem_sso(db, assertion)
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie("sim_sso_state", path="/api/auth/sso")
    auth.set_session_cookie(response, raw)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/api/auth/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    auth.revoke_session(request, db)
    auth.clear_session_cookie(response)
    return {"ok": True}


@router.get("/api/me")
def me(user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)) -> dict:
    return {
        "id": user.id,
        "display_name": user.display_name,
        "provider": user.provider,
        "roles": auth.user_roles(db, user.id),
    }


@router.get("/api/instruments")
def instruments(
    user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)
) -> list[dict]:
    rows = list(
        db.scalars(
            select(models.SimInstrument)
            .where(models.SimInstrument.active.is_(True))
            .order_by(models.SimInstrument.display_name.asc())
        )
    )
    return [instrument_view(i) for i in rows]


@router.post("/api/sessions")
def create_session(
    payload: SessionCreateRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    settings = get_settings()
    instrument = db.scalar(
        select(models.SimInstrument).where(
            models.SimInstrument.source_key == payload.instrument_key,
            models.SimInstrument.active.is_(True),
        )
    )
    if instrument is None or not instrument.tradable:
        raise HTTPException(status_code=404, detail="Pilot instrument not found or not tradable.")
    dataset = latest_dataset(db, instrument.id)
    if dataset is None:
        raise HTTPException(status_code=409, detail="No validated dataset is loaded for this instrument.")

    now = utcnow()
    session = models.SimSession(
        user_id=user.id,
        instrument_id=instrument.id,
        dataset_id=dataset.id,
        name=f"{instrument.display_name} practice",
        status="running",
        control_mode="student",
        rate=settings.default_rate,
        base_sim_time=as_utc(dataset.start_time),
        base_server_time=now,
        cursor_time=as_utc(dataset.start_time),
        start_time=as_utc(dataset.start_time),
        end_time=as_utc(dataset.end_time),
        last_bar_time=None,
    )
    db.add(session)
    db.flush()
    account = models.SimAccount(
        user_id=user.id,
        session_id=session.id,
        currency=instrument.quote_currency,
        initial_balance=payload.starting_balance,
        balance=payload.starting_balance,
        high_water_mark=payload.starting_balance,
        status="active",
    )
    db.add(account)
    db.flush()
    create_default_rules(db, session.id)
    snapshot_account(db, session, account)
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="session.created",
            entity_type="sim_session",
            entity_id=session.id,
            meta={"instrument_key": instrument.source_key, "dataset_id": dataset.id},
        )
    )
    db.commit()
    state = session_state(db, session, user)
    db.commit()
    return state


@router.get("/api/sessions")
def list_sessions(
    user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)
) -> list[dict]:
    rows = list(
        db.scalars(
            select(models.SimSession)
            .where(models.SimSession.user_id == user.id)
            .order_by(models.SimSession.created_at.desc())
            .limit(30)
        )
    )
    for session in rows:
        advance_session(db, session)
    db.commit()
    return [session_summary(db, s) for s in rows]


@router.get("/api/sessions/{session_id}")
def get_session(
    session_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> dict:
    session = _session_for(db, session_id, user)
    state = session_state(db, session, user)
    db.commit()
    return state


@router.get("/api/sessions/{session_id}/candles")
def get_candles(
    session_id: str,
    timeframe: str | None = None,
    limit: int = 1500,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> dict:
    session = _session_for(db, session_id, user)
    advance_session(db, session)
    dataset = db.get(models.SimDataset, session.dataset_id)
    target_tf = (timeframe or dataset.timeframe).strip().upper()
    try:
        validate_target_timeframe(dataset.timeframe, target_tf)
    except TimeframeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    base_tf = TIMEFRAME_SECONDS[dataset.timeframe]
    target_seconds = TIMEFRAME_SECONDS[target_tf]
    cursor = as_utc(session.cursor_time)
    cutoff = cursor - timedelta(seconds=base_tf)
    visible_until = cursor - timedelta(seconds=target_seconds)
    limit = max(1, min(limit, 5000))
    fetch_limit = limit if target_tf == dataset.timeframe else min(20000, limit * (target_seconds // base_tf) + target_seconds // base_tf)
    rows = list(
        db.scalars(
            select(models.SimCandle)
            .where(
                models.SimCandle.dataset_id == session.dataset_id,
                models.SimCandle.open_time >= session.start_time,
                models.SimCandle.open_time <= cutoff,
            )
            .order_by(models.SimCandle.open_time.desc())
            .limit(fetch_limit)
        )
    )
    rows.reverse()
    if target_tf == dataset.timeframe:
        candles = [
            {
                "time": int(as_utc(row.open_time).timestamp()),
                "open": row.open,
                "high": row.high,
                "low": row.low,
                "close": row.close,
            }
            for row in rows
        ]
    else:
        candles = aggregate_rows(
            [
                {
                    "open_time": as_utc(row.open_time),
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                }
                for row in rows
            ],
            base_timeframe=dataset.timeframe,
            target_timeframe=target_tf,
        )[-limit:]
    db.commit()
    return {
        "session_id": session.id,
        "sim_time": session.cursor_time.isoformat(),
        "visible_until": visible_until.isoformat(),
        "timeframe": target_tf,
        "base_timeframe": dataset.timeframe,
        "candles": candles,
    }


@router.get("/api/sessions/{session_id}/ticks")
def get_ticks(
    session_id: str,
    limit: int = 500,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> dict:
    session = _session_for(db, session_id, user)
    advance_session(db, session)
    dataset = db.get(models.SimDataset, session.dataset_id)
    limit = max(1, min(limit, 5000))
    cutoff = released_tick_cutoff(session, dataset)
    rows: list[models.SimTick] = []
    if cutoff is not None:
        rows = list(
            db.scalars(
                select(models.SimTick)
                .where(
                    models.SimTick.dataset_id == session.dataset_id,
                    models.SimTick.tick_time >= session.start_time,
                    models.SimTick.tick_time < cutoff,
                )
                .order_by(models.SimTick.tick_time.desc())
                .limit(limit)
            )
        )
    rows.reverse()
    db.commit()
    return {
        "session_id": session.id,
        "sim_time": session.cursor_time.isoformat(),
        "tick_count": int(dataset.tick_count or 0),
        "ticks": [{"time": iso(row.tick_time), "price": row.price} for row in rows],
    }


@router.post("/api/sessions/{session_id}/clock")
def clock_command(
    session_id: str,
    payload: ClockRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    session = _session_for(db, session_id, user)
    if session.control_mode == "assignment" and not _is_instructor_or_admin(db, user):
        raise HTTPException(status_code=403, detail="Students cannot control the simulation clock for an assignment.")
    try:
        event = command_clock(
            db,
            session,
            payload.action,
            rate=payload.rate,
            request_id=payload.request_id,
            actor_id=user.id,
            reason=payload.reason,
        )
    except ClockError as exc:
        db.commit()
        raise HTTPException(status_code=409, detail=exc.message) from exc
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action=f"clock.{payload.action}",
            entity_type="sim_session",
            entity_id=session.id,
            meta={"request_id": payload.request_id, "rate": payload.rate},
        )
    )
    db.commit()
    state = session_state(db, session, user)
    db.commit()
    return {"event": clock_event_view(event), "state": state}


@router.post("/api/sessions/{session_id}/orders")
def create_order(
    session_id: str,
    payload: OrderRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    session = _session_for(db, session_id, user)
    account = _account_for(db, session.id)
    if session.assignment_attempt_id:
        attempt = db.get(models.SimAssignmentAttempt, session.assignment_attempt_id)
        if attempt is not None and attempt.status in {"submitted", "graded"}:
            raise HTTPException(status_code=409, detail="This assignment attempt has been submitted and is read-only.")
    advance_session(db, session)
    try:
        order, created = place_order(
            db,
            session,
            account,
            side=payload.side,
            order_type=payload.order_type,
            volume=payload.volume,
            limit_price=payload.limit_price,
            stop_price=payload.stop_price,
            stop_loss=payload.stop_loss,
            take_profit=payload.take_profit,
            trailing_stop=payload.trailing_stop,
            idempotency_key=payload.idempotency_key,
        )
    except RiskBlocked as exc:
        db.commit()
        raise HTTPException(status_code=409, detail=exc.message) from exc
    except OrderError as exc:
        db.commit()
        raise HTTPException(status_code=422, detail=exc.message) from exc
    if created:
        snapshot_account(db, session, account)
        db.add(
            models.SimAuditEvent(
                actor_id=user.id,
                action="order.created",
                entity_type="sim_order",
                entity_id=order.id,
                meta={"side": order.side, "type": order.order_type, "volume": order.volume},
            )
        )
    db.commit()
    return {"order": order_view(order), "created": created}


@router.post("/api/sessions/{session_id}/orders/{order_id}/cancel")
def cancel_pending_order(
    session_id: str,
    order_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    session = _session_for(db, session_id, user)
    order = db.get(models.SimOrder, order_id)
    if order is None or order.session_id != session.id:
        raise HTTPException(status_code=404, detail="Order not found.")
    try:
        cancel_order(db, session, order)
    except OrderError as exc:
        db.commit()
        raise HTTPException(status_code=409, detail=exc.message) from exc
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="order.cancelled",
            entity_type="sim_order",
            entity_id=order.id,
            meta={},
        )
    )
    db.commit()
    return {"order": order_view(order)}


@router.post("/api/sessions/{session_id}/positions/{position_id}/modify")
def modify_open_position(
    session_id: str,
    position_id: str,
    payload: ModifyPositionRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    session = _session_for(db, session_id, user)
    position = db.get(models.SimPosition, position_id)
    if position is None or position.session_id != session.id:
        raise HTTPException(status_code=404, detail="Position not found.")
    advance_session(db, session)
    try:
        modify_position(
            db,
            session,
            position,
            stop_loss=payload.stop_loss,
            take_profit=payload.take_profit,
            trailing_stop=payload.trailing_stop,
            stop_loss_provided=payload.stop_loss_provided,
        )
    except RiskBlocked as exc:
        db.commit()
        raise HTTPException(status_code=409, detail=exc.message) from exc
    except OrderError as exc:
        db.commit()
        raise HTTPException(status_code=422, detail=exc.message) from exc
    db.commit()
    instrument = db.get(models.SimInstrument, session.instrument_id)
    from .valuation import quote

    q = quote(db, session, instrument)
    return {"position": position_view(position, instrument.spec, q["bid"], q["ask"])}


@router.post("/api/sessions/{session_id}/positions/{position_id}/close")
def close_open_position(
    session_id: str,
    position_id: str,
    payload: ClosePositionRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    session = _session_for(db, session_id, user)
    account = _account_for(db, session.id)
    position = db.get(models.SimPosition, position_id)
    if position is None or position.session_id != session.id:
        raise HTTPException(status_code=404, detail="Position not found.")
    advance_session(db, session)
    try:
        close_position(db, session, account, position, payload.volume)
    except OrderError as exc:
        db.commit()
        raise HTTPException(status_code=422, detail=exc.message) from exc
    snapshot_account(db, session, account)
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="position.closed",
            entity_type="sim_position",
            entity_id=position.id,
            meta={"volume": payload.volume},
        )
    )
    db.commit()
    state = session_state(db, session, user)
    db.commit()
    return {"position_id": position.id, "state": state}


@router.get("/api/admin/datasets")
def admin_list_datasets(
    user: models.SimUser = Depends(auth.require_role("admin")), db: Session = Depends(get_db)
) -> list[dict]:
    rows = list(
        db.execute(
            select(models.SimDataset, models.SimInstrument)
            .join(models.SimInstrument, models.SimInstrument.id == models.SimDataset.instrument_id)
            .order_by(models.SimDataset.created_at.desc())
        ).all()
    )
    latest_by_instrument: dict[str, str | None] = {}
    out = []
    for dataset, instrument in rows:
        if instrument.id not in latest_by_instrument:
            latest = latest_dataset(db, instrument.id)
            latest_by_instrument[instrument.id] = latest.id if latest else None
        out.append(
            {
                "id": dataset.id,
                "instrument_key": instrument.source_key,
                "display_name": instrument.display_name,
                "timeframe": dataset.timeframe,
                "version": dataset.version,
                "source_type": dataset.source_type,
                "source_label": dataset.source_label,
                "provider_category": dataset.provider_category,
                "licence_reference": dataset.licence_reference,
                "permitted_usage": dataset.permitted_usage,
                "retention_classification": dataset.retention_classification,
                "checksum": dataset.checksum,
                "row_count": dataset.row_count,
                "tick_count": int(dataset.tick_count or 0),
                "validation_state": dataset.validation_state,
                "start_time": iso(dataset.start_time),
                "end_time": iso(dataset.end_time),
                "created_at": iso(dataset.created_at),
                "is_latest": latest_by_instrument[instrument.id] == dataset.id,
            }
        )
    return out


@router.post("/api/admin/datasets/import")
def admin_import_dataset(
    payload: AdminDatasetImportRequest,
    user: models.SimUser = Depends(auth.require_role("admin")),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    if len(payload.csv_text) > 20_000_000:
        raise HTTPException(status_code=413, detail="CSV payload is too large for a direct upload (limit 20 MB).")
    try:
        rows = parse_csv_text(payload.csv_text)
        dataset = import_rows(
            db,
            instrument_key=payload.instrument_key,
            timeframe=payload.timeframe,
            version=payload.version,
            rows=rows,
            source_type=payload.source_type,
            source_label=payload.source_label,
            expected_checksum=payload.checksum,
            provider_category=payload.provider_category,
            licence_reference=payload.licence_reference,
            permitted_usage=payload.permitted_usage,
            retention_classification=payload.retention_classification,
        )
    except DatasetImportError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="dataset.imported",
            entity_type="sim_dataset",
            entity_id=dataset.id,
            meta={
                "instrument_key": payload.instrument_key.lower(),
                "timeframe": dataset.timeframe,
                "version": dataset.version,
                "source_type": dataset.source_type,
                "row_count": dataset.row_count,
            },
        )
    )
    db.commit()
    instrument = db.get(models.SimInstrument, dataset.instrument_id)
    return {
        "dataset": {
            "id": dataset.id,
            "instrument_key": instrument.source_key,
            "display_name": instrument.display_name,
            "timeframe": dataset.timeframe,
            "version": dataset.version,
            "source_type": dataset.source_type,
            "source_label": dataset.source_label,
            "checksum": dataset.checksum,
            "row_count": dataset.row_count,
            "tick_count": int(dataset.tick_count or 0),
            "validation_state": dataset.validation_state,
            "start_time": iso(dataset.start_time),
            "end_time": iso(dataset.end_time),
        }
    }


@router.post("/api/admin/datasets/ticks/import")
def admin_import_ticks(
    payload: AdminTickImportRequest,
    user: models.SimUser = Depends(auth.require_role("admin")),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    if len(payload.csv_text) > 20_000_000:
        raise HTTPException(status_code=413, detail="CSV payload is too large for a direct upload (limit 20 MB).")
    try:
        rows = parse_tick_csv_text(payload.csv_text)
        dataset = import_tick_rows(
            db,
            instrument_key=payload.instrument_key,
            timeframe=payload.timeframe,
            version=payload.version,
            rows=rows,
            expected_checksum=payload.checksum,
        )
    except DatasetImportError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="dataset.ticks_imported",
            entity_type="sim_dataset",
            entity_id=dataset.id,
            meta={
                "instrument_key": payload.instrument_key.lower(),
                "timeframe": dataset.timeframe,
                "version": dataset.version,
                "tick_count": int(dataset.tick_count or 0),
            },
        )
    )
    db.commit()
    instrument = db.get(models.SimInstrument, dataset.instrument_id)
    return {
        "dataset": {
            "id": dataset.id,
            "instrument_key": instrument.source_key,
            "display_name": instrument.display_name,
            "timeframe": dataset.timeframe,
            "version": dataset.version,
            "source_type": dataset.source_type,
            "source_label": dataset.source_label,
            "checksum": dataset.checksum,
            "row_count": dataset.row_count,
            "tick_count": int(dataset.tick_count or 0),
            "validation_state": dataset.validation_state,
            "start_time": iso(dataset.start_time),
            "end_time": iso(dataset.end_time),
        }
    }


def _is_instructor_or_admin(db: Session, user: models.SimUser) -> bool:
    return any(role in {"instructor", "admin"} for role in auth.user_roles(db, user.id))


def _class_for(db: Session, class_id: str) -> models.SimClassroom:
    classroom = db.get(models.SimClassroom, class_id)
    if classroom is None:
        raise HTTPException(status_code=404, detail="Class not found.")
    return classroom


def _assignment_for(db: Session, assignment_id: str) -> models.SimAssignment:
    assignment = db.get(models.SimAssignment, assignment_id)
    if assignment is None:
        raise HTTPException(status_code=404, detail="Assignment not found.")
    return assignment


def _can_manage_class(db: Session, user: models.SimUser, classroom: models.SimClassroom) -> bool:
    if "admin" in auth.user_roles(db, user.id):
        return True
    return classroom.instructor_user_id == user.id


def _can_manage_assignment(db: Session, user: models.SimUser, assignment: models.SimAssignment) -> bool:
    if "admin" in auth.user_roles(db, user.id):
        return True
    if assignment.created_by == user.id:
        return True
    if assignment.class_id:
        classroom = db.get(models.SimClassroom, assignment.class_id)
        if classroom is not None and classroom.instructor_user_id == user.id:
            return True
    return False


def _grade_attempt(db: Session, attempt: models.SimAssignmentAttempt) -> None:
    session = db.get(models.SimSession, attempt.session_id) if attempt.session_id else None
    total_pnl = 0.0
    trade_count = 0
    winning_trades = 0
    risk_violations = 0
    if session is not None:
        deals = list(db.scalars(select(models.SimDeal).where(models.SimDeal.session_id == session.id)))
        for deal in deals:
            if deal.deal_type in {"buy", "sell", "close"}:
                trade_count += 1
            if deal.realized_pnl > 0:
                winning_trades += 1
            total_pnl += deal.realized_pnl
        risk_violations = int(
            db.scalar(select(func.count()).select_from(models.SimRiskEvent).where(models.SimRiskEvent.session_id == session.id))
            or 0
        )
    attempt.automated_score = round(total_pnl, 2)
    attempt.grading_version = "phase2-v1"
    attempt.auto_graded_at = utcnow()
    if attempt.final_score is None:
        attempt.final_score = attempt.automated_score
    attempt.feedback = (
        f"Automated grade: realized PnL {total_pnl:.2f}, trades {trade_count}, "
        f"winning trades {winning_trades}, risk events {risk_violations}."
    )


@router.post("/api/classes")
def create_class(
    payload: CreateClassRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    if not _is_instructor_or_admin(db, user):
        raise HTTPException(status_code=403, detail="Instructor or admin role required.")
    classroom = models.SimClassroom(
        name=payload.name.strip(),
        description=payload.description,
        instructor_user_id=user.id,
    )
    db.add(classroom)
    db.flush()
    db.add(
        models.SimClassMember(
            class_id=classroom.id,
            user_id=user.id,
            role="instructor",
            status="active",
            invited_by=user.id,
            joined_at=utcnow(),
        )
    )
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="class.created",
            entity_type="sim_class",
            entity_id=classroom.id,
            meta={"name": classroom.name},
        )
    )
    db.commit()
    return {"class": {"id": classroom.id, "name": classroom.name, "description": classroom.description}}


@router.get("/api/classes")
def list_classes(
    user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)
) -> list[dict]:
    if "admin" in auth.user_roles(db, user.id):
        rows = list(db.scalars(select(models.SimClassroom).order_by(models.SimClassroom.created_at.desc())))
    else:
        member_class_ids = list(
            db.scalars(
                select(models.SimClassMember.class_id).where(
                    models.SimClassMember.user_id == user.id, models.SimClassMember.status == "active"
                )
            )
        )
        rows = list(
            db.scalars(
                select(models.SimClassroom)
                .where(models.SimClassroom.id.in_(member_class_ids))
                .order_by(models.SimClassroom.created_at.desc())
            )
        )
    out = []
    for classroom in rows:
        out.append(
            {
                "id": classroom.id,
                "name": classroom.name,
                "description": classroom.description,
                "instructor_user_id": classroom.instructor_user_id,
                "created_at": iso(classroom.created_at),
            }
        )
    return out


@router.get("/api/classes/{class_id}")
def get_class(
    class_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> dict:
    classroom = _class_for(db, class_id)
    members = list(
        db.scalars(select(models.SimClassMember).where(models.SimClassMember.class_id == class_id))
    )
    member_rows = []
    for member in members:
        member_user = db.get(models.SimUser, member.user_id)
        member_rows.append(
            {
                "user_id": member.user_id,
                "display_name": member_user.display_name if member_user else None,
                "role": member.role,
                "status": member.status,
                "joined_at": iso(member.joined_at) if member.joined_at else None,
            }
        )
    return {
        "class": {
            "id": classroom.id,
            "name": classroom.name,
            "description": classroom.description,
            "instructor_user_id": classroom.instructor_user_id,
            "created_at": iso(classroom.created_at),
        },
        "members": member_rows,
    }


@router.post("/api/classes/{class_id}/members")
def add_class_member(
    class_id: str,
    payload: AddClassMemberRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    classroom = _class_for(db, class_id)
    if not _can_manage_class(db, user, classroom):
        raise HTTPException(status_code=403, detail="Only the class instructor or an admin can add members.")
    target = None
    if payload.user_id:
        target = db.get(models.SimUser, payload.user_id)
    elif payload.email:
        target = db.scalar(select(models.SimUser).where(models.SimUser.email == payload.email))
    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")
    if payload.role not in {"student", "instructor", "assistant"}:
        raise HTTPException(status_code=422, detail="Invalid class role.")
    existing = db.scalar(
        select(models.SimClassMember).where(
            models.SimClassMember.class_id == class_id, models.SimClassMember.user_id == target.id
        )
    )
    if existing is not None:
        existing.role = payload.role
        existing.status = "active"
        existing.joined_at = existing.joined_at or utcnow()
        db.commit()
        return {"ok": True, "user_id": target.id, "status": existing.status}
    member = models.SimClassMember(
        class_id=class_id,
        user_id=target.id,
        role=payload.role,
        status="active",
        invited_by=user.id,
        joined_at=utcnow(),
    )
    db.add(member)
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="class.member_added",
            entity_type="sim_class",
            entity_id=class_id,
            meta={"user_id": target.id, "role": payload.role},
        )
    )
    db.commit()
    return {"ok": True, "user_id": target.id, "status": "active"}


@router.delete("/api/classes/{class_id}/members/{user_id}")
def remove_class_member(
    class_id: str,
    user_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    classroom = _class_for(db, class_id)
    if not _can_manage_class(db, user, classroom):
        raise HTTPException(status_code=403, detail="Only the class instructor or an admin can remove members.")
    member = db.scalar(
        select(models.SimClassMember).where(
            models.SimClassMember.class_id == class_id, models.SimClassMember.user_id == user_id
        )
    )
    if member is None:
        raise HTTPException(status_code=404, detail="Member not found.")
    member.status = "removed"
    db.commit()
    return {"ok": True}


@router.post("/api/classes/{class_id}/assignments")
def create_assignment(
    class_id: str,
    payload: CreateAssignmentRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    classroom = _class_for(db, class_id)
    if not _can_manage_class(db, user, classroom):
        raise HTTPException(status_code=403, detail="Only the class instructor or an admin can create assignments.")
    instrument = db.scalar(
        select(models.SimInstrument).where(
            models.SimInstrument.source_key == payload.instrument_key, models.SimInstrument.active.is_(True)
        )
    )
    if instrument is None or not instrument.tradable:
        raise HTTPException(status_code=404, detail="Pilot instrument not found or not tradable.")
    if payload.version:
        dataset = db.scalar(
            select(models.SimDataset).where(
                models.SimDataset.instrument_id == instrument.id,
                models.SimDataset.version == payload.version,
                models.SimDataset.validation_state == "valid",
            )
        )
        if dataset is None:
            raise HTTPException(status_code=404, detail="Dataset version not found.")
    else:
        dataset = latest_dataset(db, instrument.id)
        if dataset is None:
            raise HTTPException(status_code=409, detail="No validated dataset is loaded for this instrument.")
    due_at = None
    if payload.due_at:
        try:
            due_at = datetime.fromisoformat(payload.due_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid due_at timestamp.") from exc
    assignment = models.SimAssignment(
        class_id=class_id,
        title=payload.title.strip(),
        description=payload.description,
        created_by=user.id,
        status="draft",
        is_template=payload.is_template,
        instrument_id=instrument.id,
        dataset_id=dataset.id,
        rules=payload.rules,
        constraints=payload.constraints,
        simulation_settings=payload.simulation_settings,
        grading_policy=payload.grading_policy,
        due_at=due_at,
    )
    db.add(assignment)
    db.flush()
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="assignment.created",
            entity_type="sim_assignment",
            entity_id=assignment.id,
            meta={"class_id": class_id, "dataset_id": dataset.id, "instrument_key": instrument.source_key},
        )
    )
    db.commit()
    return {"assignment": {"id": assignment.id, "title": assignment.title, "status": assignment.status}}


@router.get("/api/classes/{class_id}/assignments")
def list_class_assignments(
    class_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    _class_for(db, class_id)
    query = select(models.SimAssignment).where(models.SimAssignment.class_id == class_id)
    if not _is_instructor_or_admin(db, user):
        query = query.where(models.SimAssignment.status != "draft")
    rows = list(db.scalars(query.order_by(models.SimAssignment.created_at.desc())))
    out = []
    for assignment in rows:
        out.append(
            {
                "id": assignment.id,
                "title": assignment.title,
                "description": assignment.description,
                "status": assignment.status,
                "is_template": assignment.is_template,
                "due_at": iso(assignment.due_at) if assignment.due_at else None,
                "created_at": iso(assignment.created_at),
                "published_at": iso(assignment.published_at) if assignment.published_at else None,
            }
        )
    return out


@router.get("/api/assignments/{assignment_id}")
def get_assignment(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if assignment.status == "draft" and not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=404, detail="Assignment not found.")
    instrument = db.get(models.SimInstrument, assignment.instrument_id) if assignment.instrument_id else None
    dataset = db.get(models.SimDataset, assignment.dataset_id) if assignment.dataset_id else None
    attempt = db.scalar(
        select(models.SimAssignmentAttempt).where(
            models.SimAssignmentAttempt.assignment_id == assignment_id,
            models.SimAssignmentAttempt.student_user_id == user.id,
        )
    )
    return {
        "assignment": {
            "id": assignment.id,
            "class_id": assignment.class_id,
            "title": assignment.title,
            "description": assignment.description,
            "status": assignment.status,
            "is_template": assignment.is_template,
            "rules": assignment.rules,
            "constraints": assignment.constraints,
            "simulation_settings": assignment.simulation_settings,
            "grading_policy": assignment.grading_policy,
            "due_at": iso(assignment.due_at) if assignment.due_at else None,
            "instrument_key": instrument.source_key if instrument else None,
            "dataset_version": dataset.version if dataset else None,
            "dataset_id": dataset.id if dataset else None,
        },
        "attempt": (
            {
                "id": attempt.id,
                "status": attempt.status,
                "session_id": attempt.session_id,
                "automated_score": attempt.automated_score,
                "manual_score": attempt.manual_score,
                "final_score": attempt.final_score,
                "submitted_at": iso(attempt.submitted_at) if attempt.submitted_at else None,
            }
            if attempt
            else None
        ),
    }


@router.patch("/api/assignments/{assignment_id}")
def update_assignment(
    assignment_id: str,
    payload: UpdateAssignmentRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=403, detail="Only the assignment owner or an admin can edit it.")
    if assignment.status != "draft":
        raise HTTPException(status_code=409, detail="Published or closed assignments cannot be edited.")
    if payload.title is not None:
        assignment.title = payload.title.strip()
    if payload.description is not None:
        assignment.description = payload.description
    if payload.rules is not None:
        assignment.rules = payload.rules
    if payload.constraints is not None:
        assignment.constraints = payload.constraints
    if payload.simulation_settings is not None:
        assignment.simulation_settings = payload.simulation_settings
    if payload.grading_policy is not None:
        assignment.grading_policy = payload.grading_policy
    if payload.due_at is not None:
        if payload.due_at == "":
            assignment.due_at = None
        else:
            try:
                assignment.due_at = datetime.fromisoformat(payload.due_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="Invalid due_at timestamp.") from exc
    db.commit()
    return {"ok": True, "assignment_id": assignment.id}


@router.post("/api/assignments/{assignment_id}/publish")
def publish_assignment(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=403, detail="Only the assignment owner or an admin can publish it.")
    if assignment.status != "draft":
        raise HTTPException(status_code=409, detail="Only draft assignments can be published.")
    assignment.status = "published"
    assignment.published_at = utcnow()
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="assignment.published",
            entity_type="sim_assignment",
            entity_id=assignment.id,
            meta={},
        )
    )
    db.commit()
    return {"ok": True, "status": assignment.status}


@router.post("/api/assignments/{assignment_id}/close")
def close_assignment(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=403, detail="Only the assignment owner or an admin can close it.")
    assignment.status = "closed"
    assignment.closed_at = utcnow()
    db.commit()
    return {"ok": True, "status": assignment.status}


@router.post("/api/assignments/{assignment_id}/participate")
def participate_assignment(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if assignment.status != "published":
        raise HTTPException(status_code=409, detail="This assignment is not open.")
    if assignment.instrument_id is None or assignment.dataset_id is None:
        raise HTTPException(status_code=409, detail="Assignment has no locked dataset.")
    attempt = db.scalar(
        select(models.SimAssignmentAttempt).where(
            models.SimAssignmentAttempt.assignment_id == assignment_id,
            models.SimAssignmentAttempt.student_user_id == user.id,
        )
    )
    if attempt is None:
        attempt = models.SimAssignmentAttempt(
            assignment_id=assignment_id,
            student_user_id=user.id,
            status="not_started",
        )
        db.add(attempt)
        db.flush()
    if attempt.session_id:
        session = db.get(models.SimSession, attempt.session_id)
        if session is not None:
            db.commit()
            state = session_state(db, session, user)
            db.commit()
            return {"attempt_id": attempt.id, "session": state}
    instrument = db.get(models.SimInstrument, assignment.instrument_id)
    dataset = db.get(models.SimDataset, assignment.dataset_id)
    settings = get_settings()
    balance = float(assignment.simulation_settings.get("starting_balance", settings.default_balance))
    now = utcnow()
    session = models.SimSession(
        user_id=user.id,
        instrument_id=instrument.id,
        dataset_id=dataset.id,
        assignment_attempt_id=attempt.id,
        name=f"{assignment.title} attempt",
        status="paused",
        control_mode="assignment",
        rate=settings.default_rate,
        base_sim_time=as_utc(dataset.start_time),
        base_server_time=now,
        cursor_time=as_utc(dataset.start_time),
        start_time=as_utc(dataset.start_time),
        end_time=as_utc(dataset.end_time),
    )
    db.add(session)
    db.flush()
    account = models.SimAccount(
        user_id=user.id,
        session_id=session.id,
        currency=instrument.quote_currency,
        initial_balance=balance,
        balance=balance,
        high_water_mark=balance,
        status="active",
    )
    db.add(account)
    db.flush()
    create_default_rules(db, session.id)
    snapshot_account(db, session, account)
    attempt.session_id = session.id
    attempt.status = "in_progress"
    attempt.started_at = attempt.started_at or now
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="assignment.participated",
            entity_type="sim_assignment",
            entity_id=assignment.id,
            meta={"attempt_id": attempt.id, "session_id": session.id},
        )
    )
    db.commit()
    state = session_state(db, session, user)
    db.commit()
    return {"attempt_id": attempt.id, "session": state}


@router.post("/api/assignments/{assignment_id}/submit")
def submit_assignment(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    attempt = db.scalar(
        select(models.SimAssignmentAttempt).where(
            models.SimAssignmentAttempt.assignment_id == assignment_id,
            models.SimAssignmentAttempt.student_user_id == user.id,
        )
    )
    if attempt is None or attempt.session_id is None:
        raise HTTPException(status_code=404, detail="No attempt found for this assignment.")
    if attempt.status in {"submitted", "graded"}:
        raise HTTPException(status_code=409, detail="This attempt has already been submitted.")
    attempt.status = "submitted"
    attempt.submitted_at = utcnow()
    _grade_attempt(db, attempt)
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="assignment.submitted",
            entity_type="sim_assignment",
            entity_id=assignment.id,
            meta={"attempt_id": attempt.id, "automated_score": attempt.automated_score},
        )
    )
    db.commit()
    return {
        "ok": True,
        "attempt_id": attempt.id,
        "automated_score": attempt.automated_score,
        "final_score": attempt.final_score,
    }


@router.get("/api/assignments/{assignment_id}/submissions")
def list_submissions(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    assignment = _assignment_for(db, assignment_id)
    if not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=403, detail="Only the assignment owner or an admin can view submissions.")
    attempts = list(
        db.scalars(
            select(models.SimAssignmentAttempt).where(
                models.SimAssignmentAttempt.assignment_id == assignment_id
            )
        )
    )
    out = []
    for attempt in attempts:
        student = db.get(models.SimUser, attempt.student_user_id)
        out.append(
            {
                "attempt_id": attempt.id,
                "student_user_id": attempt.student_user_id,
                "display_name": student.display_name if student else None,
                "status": attempt.status,
                "started_at": iso(attempt.started_at) if attempt.started_at else None,
                "submitted_at": iso(attempt.submitted_at) if attempt.submitted_at else None,
                "automated_score": attempt.automated_score,
                "manual_score": attempt.manual_score,
                "final_score": attempt.final_score,
                "feedback": attempt.feedback,
            }
        )
    return out


@router.post("/api/assignments/{assignment_id}/attempts/{attempt_id}/grade")
def manual_grade(
    assignment_id: str,
    attempt_id: str,
    payload: ManualGradeRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=403, detail="Only the assignment owner or an admin can grade submissions.")
    attempt = db.get(models.SimAssignmentAttempt, attempt_id)
    if attempt is None or attempt.assignment_id != assignment_id:
        raise HTTPException(status_code=404, detail="Attempt not found.")
    if attempt.status not in {"submitted", "graded"}:
        raise HTTPException(status_code=409, detail="Only submitted attempts can be graded.")
    attempt.manual_score = payload.manual_score
    attempt.final_score = payload.manual_score
    attempt.feedback = payload.feedback or attempt.feedback
    attempt.manual_graded_by = user.id
    attempt.manual_graded_at = utcnow()
    attempt.status = "graded"
    db.add(
        models.SimAuditEvent(
            actor_id=user.id,
            action="assignment.manually_graded",
            entity_type="sim_assignment_attempt",
            entity_id=attempt.id,
            meta={"manual_score": payload.manual_score},
        )
    )
    db.commit()
    return {"ok": True, "final_score": attempt.final_score}


@router.get("/api/assignments/{assignment_id}/report")
def assignment_report(
    assignment_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> dict:
    assignment = _assignment_for(db, assignment_id)
    if not _can_manage_assignment(db, user, assignment):
        raise HTTPException(status_code=403, detail="Only the assignment owner or an admin can view reports.")
    attempts = list(
        db.scalars(
            select(models.SimAssignmentAttempt).where(
                models.SimAssignmentAttempt.assignment_id == assignment_id
            )
        )
    )
    submitted = [a for a in attempts if a.status in {"submitted", "graded"}]
    scores = [a.final_score for a in submitted if a.final_score is not None]
    return {
        "assignment_id": assignment.id,
        "title": assignment.title,
        "status": assignment.status,
        "participants": len(attempts),
        "submitted": len(submitted),
        "graded": len([a for a in attempts if a.status == "graded"]),
        "average_score": (sum(scores) / len(scores)) if scores else None,
        "min_score": min(scores) if scores else None,
        "max_score": max(scores) if scores else None,
    }


@router.post("/api/sessions/{session_id}/journal")
def create_journal_entry(
    session_id: str,
    payload: JournalEntryRequest,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
    _: None = Depends(auth.require_csrf),
) -> dict:
    session = _session_for(db, session_id, user)
    entry = models.SimJournalEntry(
        session_id=session.id,
        user_id=user.id,
        entry_type=payload.entry_type,
        content=payload.content,
    )
    db.add(entry)
    db.commit()
    return {"entry_id": entry.id, "created_at": iso(entry.created_at)}


@router.get("/api/sessions/{session_id}/journal")
def list_journal_entries(
    session_id: str,
    user: models.SimUser = Depends(auth.current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    session = _session_for(db, session_id, user)
    rows = list(
        db.scalars(
            select(models.SimJournalEntry)
            .where(models.SimJournalEntry.session_id == session.id)
            .order_by(models.SimJournalEntry.created_at.desc())
        )
    )
    return [
        {
            "id": row.id,
            "entry_type": row.entry_type,
            "content": row.content,
            "created_at": iso(row.created_at),
        }
        for row in rows
    ]


@router.get("/api/instructor/dashboard")
def instructor_dashboard(
    user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)
) -> dict:
    if not _is_instructor_or_admin(db, user):
        raise HTTPException(status_code=403, detail="Instructor or admin role required.")
    if "admin" in auth.user_roles(db, user.id):
        classes = list(db.scalars(select(models.SimClassroom)))
    else:
        classes = list(
            db.scalars(select(models.SimClassroom).where(models.SimClassroom.instructor_user_id == user.id))
        )
    class_rows = []
    for classroom in classes:
        assignment_count = int(
            db.scalar(
                select(func.count()).select_from(models.SimAssignment).where(
                    models.SimAssignment.class_id == classroom.id
                )
            )
            or 0
        )
        member_count = int(
            db.scalar(
                select(func.count()).select_from(models.SimClassMember).where(
                    models.SimClassMember.class_id == classroom.id,
                    models.SimClassMember.status == "active",
                )
            )
            or 0
        )
        class_rows.append(
            {
                "id": classroom.id,
                "name": classroom.name,
                "assignment_count": assignment_count,
                "member_count": member_count,
            }
        )
    return {"classes": class_rows}


@router.get("/api/student/dashboard")
def student_dashboard(
    user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)
) -> dict:
    member_class_ids = list(
        db.scalars(
            select(models.SimClassMember.class_id).where(
                models.SimClassMember.user_id == user.id, models.SimClassMember.status == "active"
            )
        )
    )
    classes = list(
        db.scalars(select(models.SimClassroom).where(models.SimClassroom.id.in_(member_class_ids)))
    )
    assignments = list(
        db.scalars(
            select(models.SimAssignment).where(
                models.SimAssignment.class_id.in_(member_class_ids),
                models.SimAssignment.status.in_(["published", "closed"]),
            )
        )
    )
    attempts = list(
        db.scalars(
            select(models.SimAssignmentAttempt).where(
                models.SimAssignmentAttempt.student_user_id == user.id
            )
        )
    )
    attempt_by_assignment = {a.assignment_id: a for a in attempts}
    assignment_rows = []
    for assignment in assignments:
        attempt = attempt_by_assignment.get(assignment.id)
        assignment_rows.append(
            {
                "id": assignment.id,
                "title": assignment.title,
                "status": assignment.status,
                "due_at": iso(assignment.due_at) if assignment.due_at else None,
                "attempt_status": attempt.status if attempt else "not_started",
                "final_score": attempt.final_score if attempt else None,
            }
        )
    return {
        "classes": [{"id": c.id, "name": c.name} for c in classes],
        "assignments": assignment_rows,
    }


@router.get("/api/trader/dashboard")
def trader_dashboard(
    user: models.SimUser = Depends(auth.current_user), db: Session = Depends(get_db)
) -> list[dict]:
    rows = list(
        db.scalars(
            select(models.SimSession)
            .where(models.SimSession.user_id == user.id)
            .order_by(models.SimSession.created_at.desc())
            .limit(30)
        )
    )
    for session in rows:
        advance_session(db, session)
    db.commit()
    return [session_summary(db, s) for s in rows]
