import { useState } from 'react';
import type { AuthConfig } from '../types';
import { ApiError } from '../lib/api';
import { loadedDataSummary } from '../lib/datasetSource';

interface Props {
  config: AuthConfig;
  onDevLogin: (name?: string) => Promise<void>;
}

export function Login({ config, onDevLogin }: Props) {
  const [name, setName] = useState('Demo trader');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function enter() {
    setBusy(true);
    setError(null);
    try {
      await onDevLogin(name.trim() || undefined);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not sign in.');
    } finally {
      setBusy(false);
    }
  }

  const datasets = config.datasets ?? [];

  return (
    <div className="login-shell">
      <div className="login-glow" />
      <section className="login-card">
        <div className="brand brand-large">
          <img className="brand-mark" src="/tradelens-logo.png" alt="TradeLens" />
          <div>
            <b>
              TradeLens <i>Simulator</i>
            </b>
            <small>Trading practice workspace</small>
          </div>
        </div>
        <h1>Practice the process, not just the outcome.</h1>
        <p className="login-copy">
          Replay markets with a server-controlled clock, simulated execution, and risk rules. No real money and no
          broker connection.
        </p>
        <div className="login-points">
          <span>Server-authoritative clock</span>
          <span>No future data leakage</span>
          <span>Risk rules on every order</span>
        </div>

        {error && <div className="inline-error">{error}</div>}

        {config.sso_enabled && (
          <a className="btn btn-primary btn-block" href="/api/auth/sso/start">
            Continue with TradeLens
          </a>
        )}

        {config.dev_auth && (
          <div className="dev-login">
            {config.sso_enabled && <div className="divider">or</div>}
            <label htmlFor="display-name">Display name</label>
            <input
              id="display-name"
              value={name}
              maxLength={80}
              onChange={(e) => setName(e.target.value)}
              autoComplete="off"
            />
            <button className="btn btn-primary btn-block" onClick={() => enter()} disabled={busy}>
              {busy ? 'Opening workspace…' : 'Enter demo workspace'}
            </button>
            <p className="login-note">
              Local demo sign-in is enabled. It creates a trader account only. Disable <code>SIM_DEV_AUTH</code> in
              production and on shared deployments with real data.
            </p>
          </div>
        )}

        {!config.dev_auth && !config.sso_enabled && (
          <div className="inline-error">No sign-in method is enabled on this simulator service.</div>
        )}

        <p className="login-disclaimer">
          Educational use only. Simulated results are not a promise of future performance. {loadedDataSummary(datasets)}
        </p>
      </section>
    </div>
  );
}
