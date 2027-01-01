import { useCallback, useEffect, useRef, useState } from 'react';
import type { AuthConfig, Candle, Instrument, SessionState, User } from './types';
import { ApiError, api } from './lib/api';
import { money, num, simTime } from './lib/format';
import { loadedDataSummary, sessionDataSummary } from './lib/datasetSource';
import { Login } from './components/Login';
import { AdminPanel } from './components/AdminPanel';
import { ChartPanel } from './components/ChartPanel';
import { ClassroomPanel } from './components/ClassroomPanel';
import { JournalPanel } from './components/JournalPanel';
import { AccountPanel } from './components/AccountPanel';
import { OrderTicket } from './components/OrderTicket';
import { BottomPanel } from './components/BottomPanel';

const RATE_OPTIONS = [30, 365, 3600];

function errorMessage(err: unknown): string {
  return err instanceof ApiError ? err.message : 'Something went wrong. Try again.';
}

function isAdminPath(): boolean {
  return window.location.pathname.replace(/\/+$/, '') === '/admin';
}

export default function App() {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [activeKey, setActiveKey] = useState('eurusd');
  const [session, setSession] = useState<SessionState | null>(null);
  const [candles, setCandles] = useState<Candle[]>([]);
  const [chartTimeframe, setChartTimeframe] = useState('M1');
  const [showAdmin, setShowAdmin] = useState(isAdminPath);
  const [showClassroom, setShowClassroom] = useState(false);
  const [booting, setBooting] = useState(true);
  const [starting, setStarting] = useState(false);
  const [clockBusy, setClockBusy] = useState(false);
  const [closingId, setClosingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const sessionIdRef = useRef<string | null>(null);
  const activeKeyRef = useRef('eurusd');
  const chartTimeframeRef = useRef('M1');
  const refreshingRef = useRef(false);
  const startingRef = useRef(false);

  const refreshNow = useCallback(async (id: string) => {
    if (refreshingRef.current) return;
    refreshingRef.current = true;
    try {
      const candleResponse = await api.candles(id, chartTimeframeRef.current);
      const state = await api.session(id);
      if (sessionIdRef.current === id) {
        setCandles(candleResponse.candles);
        setSession(state);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        sessionIdRef.current = null;
        setSession(null);
        setCandles([]);
        setUser(null);
      }
      throw err;
    } finally {
      refreshingRef.current = false;
    }
  }, []);

  async function startSession(desiredKey?: string) {
    if (startingRef.current) return;
    startingRef.current = true;
    setStarting(true);
    setError(null);
    try {
      const list = instruments.length ? instruments : await api.instruments();
      setInstruments(list);
      const wanted = desiredKey ?? activeKeyRef.current;
      const chosen = list.find((i) => i.key === wanted) ?? list.find((i) => i.key === 'eurusd') ?? list[0];
      if (!chosen) throw new Error('No pilot instruments are loaded.');
      const state = await api.createSession(chosen.key);
      activeKeyRef.current = chosen.key;
      setActiveKey(chosen.key);
      const baseTf = state.session.dataset.timeframe;
      chartTimeframeRef.current = baseTf;
      setChartTimeframe(baseTf);
      sessionIdRef.current = state.session.id;
      setSession(state);
      setCandles([]);
      try {
        await refreshNow(state.session.id);
      } catch {
        // The session is created; the polling loop will retry data reads.
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUser(null);
      } else {
        setError(errorMessage(err));
      }
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  }

  async function resumeSession(id: string) {
    if (startingRef.current) return;
    startingRef.current = true;
    setStarting(true);
    setError(null);
    try {
      const list = instruments.length ? instruments : await api.instruments();
      setInstruments(list);
      const state = await api.session(id);
      activeKeyRef.current = state.session.instrument.key;
      setActiveKey(state.session.instrument.key);
      const baseTf = state.session.dataset.timeframe;
      chartTimeframeRef.current = baseTf;
      setChartTimeframe(baseTf);
      sessionIdRef.current = state.session.id;
      setSession(state);
      setCandles([]);
      try {
        await refreshNow(state.session.id);
      } catch {
        // The session is resumed; the polling loop will retry data reads.
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUser(null);
      } else {
        setError(errorMessage(err));
      }
    } finally {
      startingRef.current = false;
      setStarting(false);
    }
  }

  async function openWorkspace(desiredKey?: string) {
    try {
      const sessions = await api.listSessions();
      if (sessions.length > 0) {
        await resumeSession(sessions[0].id);
      } else {
        await startSession(desiredKey);
      }
    } catch (err) {
      setError(errorMessage(err));
      await startSession(desiredKey);
    }
  }

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const cfg = await api.authConfig();
        if (cancelled) return;
        setConfig(cfg);
        try {
          const me = await api.me();
          if (cancelled) return;
          setUser(me);
          await openWorkspace();
        } catch (err) {
          if (!(err instanceof ApiError && err.status === 401)) {
            setError(errorMessage(err));
          }
        }
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        if (!cancelled) setBooting(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // Initial boot only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const liveSessionId = session?.session.id;
  useEffect(() => {
    if (!liveSessionId) return;
    let cancelled = false;
    const tick = async () => {
      if (refreshingRef.current) return;
      refreshingRef.current = true;
      try {
        const candleResponse = await api.candles(liveSessionId, chartTimeframeRef.current);
        const state = await api.session(liveSessionId);
        if (!cancelled && sessionIdRef.current === liveSessionId) {
          setCandles(candleResponse.candles);
          setSession(state);
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 401 && !cancelled) {
          sessionIdRef.current = null;
          setSession(null);
          setCandles([]);
          setUser(null);
        }
      } finally {
        refreshingRef.current = false;
      }
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [liveSessionId]);

  async function handleDevLogin(name?: string) {
    await api.devLogin(name);
    const me = await api.me();
    setUser(me);
    await openWorkspace('eurusd');
  }

  async function handleLogout() {
    try {
      await api.logout();
    } catch {
      // Clear local state even if the request fails.
    }
    sessionIdRef.current = null;
    activeKeyRef.current = 'eurusd';
    chartTimeframeRef.current = 'M1';
    setChartTimeframe('M1');
    setShowAdmin(false);
    setSession(null);
    setCandles([]);
    setInstruments([]);
    setUser(null);
  }

  async function handleTimeframeChange(timeframe: string) {
    const id = sessionIdRef.current;
    if (!id) return;
    chartTimeframeRef.current = timeframe;
    setChartTimeframe(timeframe);
    try {
      await refreshNow(id);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function handleAdminImported() {
    const cfg = await api.authConfig();
    setConfig(cfg);
    const id = sessionIdRef.current;
    if (id) {
      try {
        await refreshNow(id);
      } catch {
        // Keep the workspace usable if a refresh fails.
      }
    }
  }

  async function handleSwitchInstrument(key: string) {
    if (key === activeKey && session) return;
    await startSession(key);
  }

  async function handleClock(action: string, rate?: number) {
    const id = sessionIdRef.current;
    if (!id) return;
    setClockBusy(true);
    try {
      const result = await api.clock(id, action, rate);
      if (sessionIdRef.current === id) setSession(result.state);
      await refreshNow(id);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setClockBusy(false);
    }
  }

  async function handleOrder(payload: Record<string, unknown>) {
    const id = sessionIdRef.current;
    if (!id) throw new Error('No active session.');
    await api.placeOrder(id, payload);
    await refreshNow(id);
  }

  async function handleClosePosition(positionId: string) {
    const id = sessionIdRef.current;
    if (!id) return;
    setClosingId(positionId);
    try {
      const result = await api.closePosition(id, positionId);
      if (sessionIdRef.current === id) setSession(result.state);
      await refreshNow(id);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setClosingId(null);
    }
  }

  async function handleCancelOrder(orderId: string) {
    const id = sessionIdRef.current;
    if (!id) return;
    try {
      await api.cancelOrder(id, orderId);
      await refreshNow(id);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  if (booting) {
    return (
      <div className="boot-screen">
        <img className="brand-mark" src="/tradelens-logo.png" alt="TradeLens" />
        <p>Loading simulator…</p>
      </div>
    );
  }

  if (!config) {
    return (
      <div className="boot-screen">
        <img className="brand-mark" src="/tradelens-logo.png" alt="TradeLens" />
        <p>Simulator service is not reachable.</p>
        {error && <div className="inline-error">{error}</div>}
      </div>
    );
  }

  if (!user) {
    return <Login config={config} onDevLogin={handleDevLogin} />;
  }

  const activeInstrument = instruments.find((i) => i.key === activeKey);
  const loadedDatasets = config.datasets ?? [];
  const currentDataset = session?.session.dataset;
  const status = session?.session.status ?? 'paused';
  const rate = session?.session.rate ?? 365;
  const rateOptions = RATE_OPTIONS.includes(rate) ? RATE_OPTIONS : [...RATE_OPTIONS, rate].sort((a, b) => a - b);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <img className="brand-mark" src="/tradelens-logo.png" alt="TradeLens" />
          <div>
            <b>
              TradeLens <i>Simulator</i>
            </b>
            <small>Practice terminal</small>
          </div>
        </div>

        <nav className="instrument-tabs" aria-label="Pilot instruments">
          {instruments.map((instrument) => (
            <button
              key={instrument.key}
              className={`instrument-tab ${instrument.key === activeKey ? 'active' : ''}`}
              onClick={() => handleSwitchInstrument(instrument.key)}
              disabled={starting}
            >
              <span>{instrument.display_name}</span>
              <small>{instrument.deriv_symbol}</small>
            </button>
          ))}
        </nav>

        {session && (
          <div className="clock-bar">
            <div className="clock-time">
              <small>
                <i className={`dot dot-${status}`} /> Simulated time · UTC
              </small>
              <b>{simTime(session.session.sim_time)}</b>
            </div>
            {session.session.control_mode !== 'assignment' && (
              <div className="clock-controls">
                <select
                aria-label="Clock speed"
                value={rate}
                onChange={(e) => handleClock('set_rate', Number(e.target.value))}
                disabled={clockBusy || status === 'finished'}
              >
                {rateOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}× {option === 365 ? '(default)' : ''}
                  </option>
                ))}
              </select>
              <button
                className="btn btn-small btn-ghost"
                onClick={() => handleClock(status === 'running' ? 'pause' : 'resume')}
                disabled={clockBusy || status === 'finished'}
              >
                {status === 'running' ? 'Pause' : 'Resume'}
              </button>
              <button
                className="btn btn-small btn-ghost danger"
                onClick={() => {
                  if (window.confirm('Finish this session? New orders will be blocked.')) handleClock('finish');
                }}
                disabled={clockBusy || status === 'finished'}
              >
                Finish
              </button>
              </div>
            )}
            {session.session.control_mode === 'assignment' && (
              <span className="badge badge-muted">Assignment session</span>
            )}
          </div>
        )}

        <div className="user-box">
          <div>
            <b>{user.display_name}</b>
            <small>{user.roles.join(' · ') || 'trader'}</small>
          </div>
          <button className="btn btn-small btn-ghost" onClick={() => setShowClassroom((value) => !value)}>
            Classroom
          </button>
          {user.roles.includes('admin') && (
            <button className="btn btn-small btn-ghost" onClick={() => setShowAdmin((value) => !value)}>
              Data admin
            </button>
          )}
          <button className="btn btn-small btn-ghost" onClick={handleLogout}>
            Sign out
          </button>
        </div>
      </header>

      {showAdmin && user.roles.includes('admin') && (
        <AdminPanel instruments={instruments} onClose={() => setShowAdmin(false)} onImported={handleAdminImported} />
      )}

      {showClassroom && (
        <ClassroomPanel
          user={user}
          onClose={() => setShowClassroom(false)}
          onOpenSession={async (id) => {
            await resumeSession(id);
            setShowClassroom(false);
          }}
        />
      )}

      {error && (
        <div className="global-error">
          <span>{error}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss error">
            ×
          </button>
        </div>
      )}

      {starting && (
        <div className="loading-strip">
          <span className="spinner" /> Starting practice session…
        </div>
      )}

      {!session ? (
        <div className="no-session">
          <section className="panel">
            <h2>No active session</h2>
            <p>Start a practice session on a pilot instrument to load the chart and order ticket.</p>
            <button className="btn btn-primary" onClick={() => startSession()} disabled={starting}>
              Start practice session
            </button>
          </section>
        </div>
      ) : (
        <div className="workspace">
          <aside className="sidebar">
            <section className="panel market-panel">
              <div className="panel-heading">
                <h3>Pilot market watch</h3>
                <span className="badge badge-muted">2 verified</span>
              </div>
              <div className="watch-list">
                {instruments.map((instrument) => (
                  <button
                    key={instrument.key}
                    className={`watch-item ${instrument.key === activeKey ? 'active' : ''}`}
                    onClick={() => handleSwitchInstrument(instrument.key)}
                    disabled={starting}
                  >
                    <div className="watch-top">
                      <b>{instrument.display_name}</b>
                      <span className={`badge ${instrument.market_class === 'synthetic' ? 'badge-synth' : 'badge-fx'}`}>
                        {instrument.market_class}
                      </span>
                    </div>
                    <div className="watch-sub">
                      <span>{instrument.key}</span>
                      <span>{instrument.deriv_symbol}</span>
                    </div>
                    <div className="watch-meta">
                      <span>Spread {num(instrument.spec.spread_price, instrument.spec.price_precision)}</span>
                      <span>1:{Math.round(1 / instrument.spec.margin_rate)}</span>
                    </div>
                  </button>
                ))}
              </div>
              <div className="sidebar-note">
                <b>Identity verified against TradeLens.</b> Only these two instruments are enabled in the Phase 1
                pilot. Instruments without an approved record are not tradable.
              </div>
            </section>

            <section className="panel spec-panel">
              <div className="panel-heading">
                <h3>Instrument &amp; data</h3>
              </div>
              {activeInstrument && (
                <div className="spec-list">
                  <div>
                    <small>Instrument</small>
                    <b>{activeInstrument.display_name}</b>
                  </div>
                  <div>
                    <small>Contract size</small>
                    <b>{num(activeInstrument.spec.contract_size, 0)}</b>
                  </div>
                  <div>
                    <small>Min volume / step</small>
                    <b>
                      {activeInstrument.spec.volume_min} / {activeInstrument.spec.volume_step}
                    </b>
                  </div>
                  <div>
                    <small>Spread policy</small>
                    <b>{num(activeInstrument.spec.spread_price, activeInstrument.spec.price_precision)}</b>
                  </div>
                  <div>
                    <small>Margin rate</small>
                    <b>{num(activeInstrument.spec.margin_rate * 100, 1)}%</b>
                  </div>
                  <div>
                    <small>Spec version</small>
                    <b>{activeInstrument.spec_version}</b>
                  </div>
                </div>
              )}
              <div className="sidebar-note warn">
                <b>Simulator policy, not broker specs.</b> {activeInstrument?.spec_source}
              </div>
              <div className="sidebar-note">
                <b>Data source: {session.session.dataset.source_type.toUpperCase()}.</b>{' '}
                {session.session.dataset.source_label} Checksum {session.session.dataset.checksum.slice(0, 12)}…
              </div>
            </section>
          </aside>

          <main className="center-column">
            <ChartPanel
              state={session}
              candles={candles}
              timeframe={chartTimeframe}
              onTimeframeChange={handleTimeframeChange}
            />
            <BottomPanel
              state={session}
              closingId={closingId}
              onClosePosition={handleClosePosition}
              onCancelOrder={handleCancelOrder}
            />
          </main>

          <aside className="right-column">
            <AccountPanel state={session} />
            <OrderTicket state={session} onSubmit={handleOrder} />
            <JournalPanel sessionId={session.session.id} />
            <section className="panel session-summary">
              <div className="panel-heading">
                <h3>Session</h3>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <span className={`status-tag status-${status}`}>{status}</span>
                  <button className="btn btn-small btn-ghost" onClick={() => startSession(activeKey)} disabled={starting}>
                    New
                  </button>
                </div>
              </div>
              <div className="summary-row">
                <span>Clock rate</span>
                <b>{num(rate, 0)} sim sec / real sec</b>
              </div>
              <div className="summary-row">
                <span>Data window</span>
                <b>
                  {session.session.dataset.timeframe} · {session.session.dataset.row_count} bars
                </b>
              </div>
              <div className="summary-row">
                <span>Sim window starts</span>
                <b>{simTime(session.session.start_time)}</b>
              </div>
              <div className="summary-row">
                <span>Initial balance</span>
                <b>{money(session.account.initial_balance, session.account.currency)}</b>
              </div>
              <p className="panel-footnote">
                The clock stops when the dataset ends. The simulator never extends the last price or invents future
                bars.
              </p>
            </section>
          </aside>
        </div>
      )}

      <footer className="app-footer">
        <span>
          TradeLens Trading Simulator · Educational use only · No real money, broker connection, or investment advice.
        </span>
        <span>
          Pilot instruments: v10 (synthetic) and eurusd (forex).{' '}
          {currentDataset
            ? sessionDataSummary(currentDataset, loadedDatasets)
            : loadedDataSummary(loadedDatasets)}{' '}
          Trading values are simulator policy, not confirmed broker specifications.
        </span>
      </footer>
    </div>
  );
}
