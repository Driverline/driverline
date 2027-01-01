from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def uid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SimUser(Base):
    __tablename__ = "sim_users"
    __table_args__ = (UniqueConstraint("provider", "external_subject", name="uq_sim_user_external"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    credential_tag: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimUserRole(Base):
    __tablename__ = "sim_user_roles"
    __table_args__ = (UniqueConstraint("user_id", "role", name="uq_sim_user_role"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    granted_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimSessionToken(Base):
    __tablename__ = "sim_session_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimSsoNonce(Base):
    __tablename__ = "sim_sso_nonces"

    jti: Mapped[str] = mapped_column(String(96), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SimInstrument(Base):
    __tablename__ = "sim_instruments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    source_key: Mapped[str] = mapped_column(String(48), nullable=False, unique=True)
    deriv_symbol: Mapped[str] = mapped_column(String(48), nullable=False)
    display_name: Mapped[str] = mapped_column(String(96), nullable=False)
    market_class: Mapped[str] = mapped_column(String(24), nullable=False)
    quote_currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    spec_version: Mapped[str] = mapped_column(String(48), nullable=False)
    spec_source: Mapped[str] = mapped_column(String(255), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    identity_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tradable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimDataset(Base):
    __tablename__ = "sim_datasets"
    __table_args__ = (UniqueConstraint("instrument_id", "timeframe", "version", name="uq_sim_dataset_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    instrument_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_instruments.id"), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_label: Mapped[str] = mapped_column(String(255), nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    validation_state: Mapped[str] = mapped_column(String(16), nullable=False, default="valid")
    storage_uri: Mapped[str | None] = mapped_column(String(512))
    tick_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tick_storage_uri: Mapped[str | None] = mapped_column(String(512))
    provider_category: Mapped[str] = mapped_column(String(32), nullable=False, default="licensed_historical")
    licence_reference: Mapped[str] = mapped_column(String(255), nullable=False, default="unspecified")
    permitted_usage: Mapped[str] = mapped_column(String(64), nullable=False, default="replay_education")
    retention_classification: Mapped[str] = mapped_column(String(32), nullable=False, default="permanent_licensed")
    retention_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimCandle(Base):
    __tablename__ = "sim_market_candles"

    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_datasets.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)


class SimTick(Base):
    __tablename__ = "sim_market_ticks"

    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_datasets.id"), primary_key=True)
    tick_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    price: Mapped[float] = mapped_column(Float, nullable=False)


class SimSession(Base):
    __tablename__ = "sim_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_instruments.id"), nullable=False)
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_datasets.id"), nullable=False)
    assignment_attempt_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_assignment_attempts.id", use_alter=True))
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="Practice session")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    control_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="student")
    rate: Mapped[float] = mapped_column(Float, nullable=False)
    base_sim_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    base_server_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cursor_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_bar_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimAccount(Base):
    __tablename__ = "sim_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, unique=True)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    initial_balance: Mapped[float] = mapped_column(Float, nullable=False)
    balance: Mapped[float] = mapped_column(Float, nullable=False)
    high_water_mark: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimClockEvent(Base):
    __tablename__ = "sim_clock_events"
    __table_args__ = (UniqueConstraint("session_id", "request_id", name="uq_sim_clock_request"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    server_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    sim_time_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sim_time_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    rate_before: Mapped[float] = mapped_column(Float, nullable=False)
    rate_after: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255))
    request_id: Mapped[str | None] = mapped_column(String(96))


class SimOrder(Base):
    __tablename__ = "sim_orders"
    __table_args__ = (UniqueConstraint("account_id", "idempotency_key", name="uq_sim_order_idem"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_accounts.id"), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_instruments.id"), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    limit_price: Mapped[float | None] = mapped_column(Float)
    stop_price: Mapped[float | None] = mapped_column(Float)
    stop_loss: Mapped[float | None] = mapped_column(Float)
    take_profit: Mapped[float | None] = mapped_column(Float)
    trailing_stop: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    reject_reason: Mapped[str | None] = mapped_column(String(255))
    idempotency_key: Mapped[str | None] = mapped_column(String(96))
    fill_price: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SimPosition(Base):
    __tablename__ = "sim_positions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_accounts.id"), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_instruments.id"), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_orders.id"))
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    stop_loss: Mapped[float | None] = mapped_column(Float)
    take_profit: Mapped[float | None] = mapped_column(Float)
    trailing_stop: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ambiguous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class SimDeal(Base):
    __tablename__ = "sim_deals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_accounts.id"), nullable=False, index=True)
    order_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_orders.id"))
    position_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_positions.id"))
    deal_type: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    commission: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    swap: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    sim_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SimAccountSnapshot(Base):
    __tablename__ = "sim_account_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_accounts.id"), nullable=False, index=True)
    sim_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    balance: Mapped[float] = mapped_column(Float, nullable=False)
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    used_margin: Mapped[float] = mapped_column(Float, nullable=False)
    free_margin: Mapped[float] = mapped_column(Float, nullable=False)
    margin_level: Mapped[float | None] = mapped_column(Float)
    floating_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    drawdown: Mapped[float] = mapped_column(Float, nullable=False)
    daily_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimRiskRule(Base):
    __tablename__ = "sim_risk_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    rule_type: Mapped[str] = mapped_column(String(48), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    enforcement: Mapped[str] = mapped_column(String(24), nullable=False, default="block")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimRiskEvent(Base):
    __tablename__ = "sim_risk_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_accounts.id"), nullable=False, index=True)
    rule_type: Mapped[str] = mapped_column(String(48), nullable=False)
    enforcement: Mapped[str] = mapped_column(String(24), nullable=False)
    threshold: Mapped[float | None] = mapped_column(Float)
    observed_value: Mapped[float | None] = mapped_column(Float)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    detail: Mapped[str] = mapped_column(String(255), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(36))
    position_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    sim_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SimAuditEvent(Base):
    __tablename__ = "sim_audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(96), nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimClassroom(Base):
    __tablename__ = "sim_classes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    instructor_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimClassMember(Base):
    __tablename__ = "sim_class_members"
    __table_args__ = (UniqueConstraint("class_id", "user_id", name="uq_sim_class_member"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    class_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_classes.id"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="student")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    invited_by: Mapped[str | None] = mapped_column(String(36))
    invited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SimAssignment(Base):
    __tablename__ = "sim_assignments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    class_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_classes.id"), index=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    is_template: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    template_name: Mapped[str | None] = mapped_column(String(120))
    instrument_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_instruments.id"))
    dataset_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_datasets.id"))
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    constraints: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    simulation_settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    grading_policy: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SimAssignmentAttempt(Base):
    __tablename__ = "sim_assignment_attempts"
    __table_args__ = (UniqueConstraint("assignment_id", "student_user_id", name="uq_sim_assignment_attempt"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    assignment_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_assignments.id"), nullable=False, index=True)
    student_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    session_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_sessions.id"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="not_started")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    automated_score: Mapped[float | None] = mapped_column(Float)
    manual_score: Mapped[float | None] = mapped_column(Float)
    final_score: Mapped[float | None] = mapped_column(Float)
    auto_graded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    manual_graded_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("sim_users.id"))
    manual_graded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    feedback: Mapped[str | None] = mapped_column(Text)
    grading_version: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SimJournalEntry(Base):
    __tablename__ = "sim_journal_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_sessions.id"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("sim_users.id"), nullable=False, index=True)
    entry_type: Mapped[str] = mapped_column(String(24), nullable=False, default="note")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
