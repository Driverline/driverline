import type { SessionState } from '../types';
import { money, num } from '../lib/format';

export function AccountPanel({ state }: { state: SessionState }) {
  const { account } = state;
  const pnlClass = account.floating_pnl >= 0 ? 'pos' : 'neg';
  const dailyClass = account.daily_pnl >= 0 ? 'pos' : 'neg';

  return (
    <section className="panel account-panel">
      <div className="panel-heading">
        <h3>Simulated account</h3>
        <span className="badge badge-muted">{account.currency}</span>
      </div>
      <div className="equity-block">
        <small>Equity</small>
        <strong>{money(account.equity, account.currency)}</strong>
        <span className={pnlClass}>
          Floating {money(account.floating_pnl, account.currency, true)}
        </span>
      </div>
      <div className="metric-grid">
        <div>
          <small>Balance</small>
          <b>{money(account.balance, account.currency)}</b>
        </div>
        <div>
          <small>Free margin</small>
          <b>{money(account.free_margin, account.currency)}</b>
        </div>
        <div>
          <small>Used margin</small>
          <b>{money(account.used_margin, account.currency)}</b>
        </div>
        <div>
          <small>Margin level</small>
          <b>{account.margin_level === null ? '—' : `${num(account.margin_level, 0)}%`}</b>
        </div>
        <div>
          <small>Daily P&amp;L</small>
          <b className={dailyClass}>{money(account.daily_pnl, account.currency, true)}</b>
        </div>
        <div>
          <small>Drawdown</small>
          <b>{num(account.drawdown_pct, 2)}%</b>
        </div>
      </div>
    </section>
  );
}
