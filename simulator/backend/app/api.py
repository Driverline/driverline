from __future__ import annotations

import secrets
from datetime import timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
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


class AdminTickImportRequest(BaseModel):
    instrument_key: str
    timeframe: str = "M1"
    version: str
    csv_text: str
    checksum: str | None = None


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
