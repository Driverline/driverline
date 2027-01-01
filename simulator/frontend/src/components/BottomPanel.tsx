import { useState } from 'react';
import type { SessionState } from '../types';
import { money, num, price, shortTime, titleCase } from '../lib/format';

interface Props {
  state: SessionState;
  closingId: string | null;
  onClosePosition: (positionId: string) => void;
  onCancelOrder: (orderId: string) => void;
}

type Tab = 'positions' | 'orders' | 'history' | 'risk' | 'clock';

export function BottomPanel({ state, closingId, onClosePosition, onCancelOrder }: Props) {
  const [tab, setTab] = useState<Tab>('positions');
  const precision = state.session.instrument.price_precision;
  const currency = state.account.currency;

  const tabs: { key: Tab; label: string; count?: number }[] = [
    { key: 'positions', label: 'Positions', count: state.positions.length },
    { key: 'orders', label: 'Orders', count: state.pending_orders.length },
    { key: 'history', label: 'History', count: state.deals.length },
    { key: 'risk', label: 'Risk log', count: state.risk_events.length },
    { key: 'clock', label: 'Clock log' },
  ];

  return (
    <section className="panel bottom-panel">
      <div className="tabs" role="tablist">
        {tabs.map((item) => (
          <button
            key={item.key}
            role="tab"
            aria-selected={tab === item.key}
            className={`tab ${tab === item.key ? 'active' : ''}`}
            onClick={() => setTab(item.key)}
          >
            {item.label}
            {item.count !== undefined && item.count > 0 && <span className="tab-count">{item.count}</span>}
          </button>
        ))}
      </div>

      <div className="tab-body">
        {tab === 'positions' && (
          <>
            {state.positions.length === 0 ? (
              <Empty text="No open positions. Place a simulated order to begin." />
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Side</th>
                      <th>Volume</th>
                      <th>Entry</th>
                      <th>Stop loss</th>
                      <th>Take profit</th>
                      <th>Floating P&amp;L</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {state.positions.map((p) => (
                      <tr key={p.id}>
                        <td>
                          <span className={`side-tag ${p.side}`}>{p.side.toUpperCase()}</span>
                          {p.ambiguous && <span className="mini-warn" title="OHLC ambiguity: stop loss applied first">ambiguous</span>}
                        </td>
                        <td>{num(p.volume, 2)}</td>
                        <td>{price(p.entry_price, precision)}</td>
                        <td>{price(p.stop_loss, precision)}</td>
                        <td>{price(p.take_profit, precision)}</td>
                        <td className={p.floating_pnl >= 0 ? 'pos' : 'neg'}>{money(p.floating_pnl, currency, true)}</td>
                        <td>
                          <button
                            className="btn btn-small btn-ghost"
                            disabled={closingId === p.id}
                            onClick={() => onClosePosition(p.id)}
                          >
                            {closingId === p.id ? 'Closing…' : 'Close'}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}

        {tab === 'orders' && (
          <>
            {state.orders.length === 0 ? (
              <Empty text="No orders yet." />
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Status</th>
                      <th>Side</th>
                      <th>Type</th>
                      <th>Volume</th>
                      <th>Price</th>
                      <th>SL / TP</th>
                      <th>Created</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {state.orders.map((o) => (
                      <tr key={o.id}>
                        <td>
                          <span className={`status-tag status-${o.status}`}>{o.status}</span>
                          {o.reject_reason && <div className="cell-note">{o.reject_reason}</div>}
                        </td>
                        <td>
                          <span className={`side-tag ${o.side}`}>{o.side.toUpperCase()}</span>
                        </td>
                        <td>{titleCase(o.order_type)}</td>
                        <td>{num(o.volume, 2)}</td>
                        <td>
                          {o.fill_price !== null
                            ? price(o.fill_price, precision)
                            : price(o.limit_price ?? o.stop_price, precision)}
                        </td>
                        <td>
                          {price(o.stop_loss, precision)} / {price(o.take_profit, precision)}
                        </td>
                        <td>{shortTime(o.created_at)}</td>
                        <td>
                          {o.status === 'pending' && (
                            <button className="btn btn-small btn-ghost" onClick={() => onCancelOrder(o.id)}>
                              Cancel
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}

        {tab === 'history' && (
          <>
            {state.deals.length === 0 ? (
              <Empty text="No simulated fills or closes yet." />
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Sim time</th>
                      <th>Type</th>
                      <th>Side</th>
                      <th>Volume</th>
                      <th>Price</th>
                      <th>Realized P&amp;L</th>
                      <th>Commission</th>
                      <th>Swap</th>
                    </tr>
                  </thead>
                  <tbody>
                    {state.deals.map((d) => (
                      <tr key={d.id}>
                        <td>{shortTime(d.sim_time)}</td>
                        <td>{titleCase(d.deal_type)}</td>
                        <td>
                          <span className={`side-tag ${d.side}`}>{d.side.toUpperCase()}</span>
                        </td>
                        <td>{num(d.volume, 2)}</td>
                        <td>{price(d.price, precision)}</td>
                        <td className={d.realized_pnl >= 0 ? 'pos' : 'neg'}>
                          {d.realized_pnl === 0 ? '—' : money(d.realized_pnl, currency, true)}
                        </td>
                        <td>{money(d.commission, currency)}</td>
                        <td>{d.swap === 0 ? '—' : money(d.swap, currency, true)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}

        {tab === 'risk' && (
          <>
            {state.risk_events.length === 0 ? (
              <Empty text="No risk events. Rule checks run on every order." />
            ) : (
              <div className="event-list">
                {state.risk_events.map((e) => (
                  <div className="event-row" key={e.id}>
                    <div>
                      <span className={`status-tag action-${e.action}`}>{e.action}</span>
                      <b>{titleCase(e.rule_type)}</b>
                      <span className="event-time">{shortTime(e.sim_time)}</span>
                    </div>
                    <p>{e.detail}</p>
                  </div>
                ))}
              </div>
            )}
          </>
        )}

        {tab === 'clock' && (
          <>
            {state.clock_events.length === 0 ? (
              <Empty text="Clock events will appear here after pause, resume, rate changes, or finish." />
            ) : (
              <div className="event-list">
                {state.clock_events.map((e) => (
                  <div className="event-row" key={e.id}>
                    <div>
                      <b>{titleCase(e.event_type)}</b>
                      <span className="event-time">{shortTime(e.server_time)}</span>
                    </div>
                    <p>
                      Sim time {shortTime(e.sim_time_before)} → {shortTime(e.sim_time_after)} · rate {num(e.rate_before, 0)} →{' '}
                      {num(e.rate_after, 0)} sim sec per real sec
                      {e.reason ? ` · ${e.reason}` : ''}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}

function Empty({ text }: { text: string }) {
  return <div className="empty-state">{text}</div>;
}
