from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import SimAccount, SimInstrument, SimRiskEvent, SimRiskRule, SimSession
from .timeutil import as_utc, utcnow
from .valuation import account_metrics, open_positions


class RiskBlocked(Exception):
    def __init__(self, message: str, events: list[SimRiskEvent] | None = None):
        super().__init__(message)
        self.message = message
        self.events = events or []


DEFAULT_RULES = [
    ("mandatory_stop_loss", {}, "block"),
    ("max_risk_per_trade_pct", {"value": 2.0}, "block"),
    ("daily_loss_limit_pct", {"value": 5.0}, "block"),
    ("max_drawdown_pct", {"value": 10.0}, "block"),
    ("max_open_positions", {"value": 3}, "block"),
    ("max_position_size_lots", {"value": 5.0}, "block"),
    ("max_exposure_lots", {"value": 10.0}, "block"),
    ("min_risk_reward", {"value": 1.0}, "warn_and_record"),
]


def create_default_rules(db: Session, session_id: str) -> None:
    for rule_type, params, enforcement in DEFAULT_RULES:
        db.add(
            SimRiskRule(
                session_id=session_id,
                rule_type=rule_type,
                params=params,
                enforcement=enforcement,
                active=True,
            )
        )


def _event(
    db: Session,
    session: SimSession,
    account: SimAccount,
    rule: SimRiskRule,
    threshold: float | None,
    observed: float | None,
    action: str,
    detail: str,
) -> SimRiskEvent:
    event = SimRiskEvent(
        session_id=session.id,
        account_id=account.id,
        rule_type=rule.rule_type,
        enforcement=rule.enforcement,
        threshold=threshold,
        observed_value=observed,
        action=action,
        detail=detail,
        created_at=utcnow(),
        sim_time=as_utc(session.cursor_time),
    )
    db.add(event)
    return event


def evaluate_order_risk(
    db: Session,
    session: SimSession,
    account: SimAccount,
    instrument: SimInstrument,
    side: str,
    volume: float,
    entry_ref: float,
    stop_loss: float | None,
    take_profit: float | None,
) -> list[SimRiskEvent]:
    """Evaluate active rules. Raise RiskBlocked on any blocking breach.

    Events for breaches are written even when the order is blocked, and the
    caller commits the transaction so the rejection remains auditable.
    """
    rules = list(
        db.scalars(
            select(SimRiskRule).where(SimRiskRule.session_id == session.id, SimRiskRule.active.is_(True))
        )
    )
    spec = instrument.spec
    contract_size = float(spec["contract_size"])
    metrics = account_metrics(db, session, account)
    equity = max(metrics["equity"], 0.0)
    breaches: list[SimRiskEvent] = []
    blocks: list[str] = []

    def apply(rule: SimRiskRule, breached: bool, threshold: float | None, observed: float | None, detail: str) -> None:
        if not breached:
            return
        if rule.enforcement == "block" or rule.enforcement == "terminate_assignment":
            action = "blocked"
            if rule.enforcement == "terminate_assignment":
                session.status = "finished"
                action = "terminated"
            blocks.append(detail)
        else:
            action = "warned" if rule.enforcement == "warn_and_record" else "penalised"
        breaches.append(_event(db, session, account, rule, threshold, observed, action, detail))

    for rule in rules:
        value = float(rule.params.get("value", 0) or 0)
        if rule.rule_type == "mandatory_stop_loss":
            apply(rule, stop_loss is None, None, None, "A stop loss is required by the active risk rules.")
        elif rule.rule_type == "max_risk_per_trade_pct":
            if stop_loss is not None and equity > 0:
                risk_amount = abs(entry_ref - stop_loss) * contract_size * volume
                risk_pct = risk_amount / equity * 100.0
                apply(
                    rule,
                    risk_pct > value,
                    value,
                    round(risk_pct, 4),
                    f"Trade risk {risk_pct:.2f}% of equity exceeds the {value:.2f}% limit.",
                )
        elif rule.rule_type == "daily_loss_limit_pct":
            if equity > 0:
                loss_pct = max(0.0, -float(metrics["daily_pnl"])) / equity * 100.0
                apply(
                    rule,
                    loss_pct >= value and float(metrics["daily_pnl"]) < 0,
                    value,
                    round(loss_pct, 4),
                    f"Daily loss {loss_pct:.2f}% reached the {value:.2f}% limit.",
                )
        elif rule.rule_type == "max_drawdown_pct":
            apply(
                rule,
                float(metrics["drawdown_pct"]) >= value,
                value,
                round(float(metrics["drawdown_pct"]), 4),
                f"Drawdown {metrics['drawdown_pct']:.2f}% reached the {value:.2f}% limit.",
            )
        elif rule.rule_type == "max_open_positions":
            count = len(open_positions(db, session.id))
            apply(
                rule,
                count >= int(value),
                value,
                float(count),
                f"Open position limit reached ({count}/{int(value)}).",
            )
        elif rule.rule_type == "max_position_size_lots":
            apply(
                rule,
                volume > value,
                value,
                volume,
                f"Position size {volume:g} lots exceeds the {value:g} lot limit.",
            )
        elif rule.rule_type == "max_exposure_lots":
            current = sum(float(p.volume) for p in open_positions(db, session.id))
            apply(
                rule,
                current + volume > value,
                value,
                round(current + volume, 4),
                f"Total exposure {current + volume:g} lots exceeds the {value:g} lot limit.",
            )
        elif rule.rule_type == "min_risk_reward":
            if stop_loss is not None and take_profit is not None:
                risk = abs(entry_ref - stop_loss)
                reward = abs(take_profit - entry_ref)
                ratio = reward / risk if risk > 0 else 0.0
                apply(
                    rule,
                    ratio < value,
                    value,
                    round(ratio, 4),
                    f"Risk/reward {ratio:.2f} is below the {value:.2f} minimum.",
                )

    if blocks:
        raise RiskBlocked(" ".join(blocks), breaches)
    return breaches
