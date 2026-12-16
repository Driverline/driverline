import { useEffect, useState } from 'react';
import type { SessionState } from '../types';
import { ApiError } from '../lib/api';
import { money, num } from '../lib/format';

interface Props {
  state: SessionState;
  onSubmit: (payload: Record<string, unknown>) => Promise<void>;
}

function roundTo(value: number, precision: number): string {
  return value.toFixed(precision);
}

function parseOptional(value: string): number | null {
  if (value.trim() === '') return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function OrderTicket({ state, onSubmit }: Props) {
  const { session, quote, account } = state;
  const instrument = session.instrument;
  const precision = instrument.price_precision;
  const sessionId = session.id;

  const [side, setSide] = useState<'buy' | 'sell'>('buy');
  const [orderType, setOrderType] = useState<'market' | 'limit' | 'stop'>('market');
  const [volume, setVolume] = useState('0.10');
  const [limitPrice, setLimitPrice] = useState('');
  const [stopPrice, setStopPrice] = useState('');
  const [stopLoss, setStopLoss] = useState('');
  const [takeProfit, setTakeProfit] = useState('');
  const [trailingStop, setTrailingStop] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function suggestions(forSide: 'buy' | 'sell', mid: number) {
    const sl = forSide === 'buy' ? mid * 0.998 : mid * 1.002;
    const tp = forSide === 'buy' ? mid * 1.0035 : mid * 0.9965;
    const limit = forSide === 'buy' ? mid - quote.spread : mid + quote.spread;
    const stop = forSide === 'buy' ? mid + quote.spread * 2 : mid - quote.spread * 2;
    return {
      sl: roundTo(sl, precision),
      tp: roundTo(tp, precision),
      limit: roundTo(limit, precision),
      stop: roundTo(stop, precision),
    };
  }

  useEffect(() => {
    const defaultVolume = Math.max(0.1, Number(instrument.volume_min));
    const roundedStep = Math.round(defaultVolume / Number(instrument.volume_step)) * Number(instrument.volume_step);
    setVolume(roundedStep.toFixed(String(instrument.volume_step).split('.')[1]?.length ?? 2));
    setOrderType('market');
    setTrailingStop('');
    setError(null);
    const s = suggestions(side, quote.mid);
    setStopLoss(s.sl);
    setTakeProfit(s.tp);
    setLimitPrice(s.limit);
    setStopPrice(s.stop);
    // Reset the form only when the session or instrument changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  function chooseSide(next: 'buy' | 'sell') {
    setSide(next);
    setError(null);
    const s = suggestions(next, quote.mid);
    setStopLoss(s.sl);
    setTakeProfit(s.tp);
    setLimitPrice(s.limit);
    setStopPrice(s.stop);
  }

  const priceRef =
    orderType === 'market'
      ? side === 'buy'
        ? quote.ask
        : quote.bid
      : Number(orderType === 'limit' ? limitPrice : stopPrice) || quote.mid;
  const volumeNumber = Number(volume) || 0;
  const estMargin = priceRef * Number(instrument.contract_size) * volumeNumber * Number(instrument.margin_rate);
  const slNumber = parseOptional(stopLoss);
  const estRisk =
    slNumber === null ? null : Math.abs(priceRef - slNumber) * Number(instrument.contract_size) * volumeNumber;
  const finished = session.status === 'finished';

  async function submit() {
    setError(null);
    if (!Number.isFinite(volumeNumber) || volumeNumber <= 0) {
      setError('Enter a valid volume.');
      return;
    }
    const payload: Record<string, unknown> = {
      side,
      order_type: orderType,
      volume: volumeNumber,
      stop_loss: parseOptional(stopLoss),
      take_profit: parseOptional(takeProfit),
      trailing_stop: parseOptional(trailingStop),
    };
    if (orderType === 'limit') payload.limit_price = parseOptional(limitPrice);
    if (orderType === 'stop') payload.stop_price = parseOptional(stopPrice);
    setBusy(true);
    try {
      await onSubmit(payload);
      setError(null);
      setTrailingStop('');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The order could not be placed.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel ticket-panel">
      <div className="panel-heading">
        <h3>Order ticket</h3>
        <span className="badge badge-muted">Market · M1</span>
      </div>

      <div className="side-switch" role="group" aria-label="Order side">
        <button className={`side-btn buy ${side === 'buy' ? 'active' : ''}`} onClick={() => chooseSide('buy')}>
          Buy
        </button>
        <button className={`side-btn sell ${side === 'sell' ? 'active' : ''}`} onClick={() => chooseSide('sell')}>
          Sell
        </button>
      </div>

      <div className="order-type-row">
        {(['market', 'limit', 'stop'] as const).map((type) => (
          <button
            key={type}
            className={`pill-btn ${orderType === type ? 'active' : ''}`}
            onClick={() => setOrderType(type)}
          >
            {type === 'market' ? 'Market' : type === 'limit' ? 'Limit' : 'Stop'}
          </button>
        ))}
      </div>

      <div className="field-grid">
        <label>
          Volume (lots)
          <input
            type="number"
            min={instrument.volume_min}
            max={instrument.volume_max}
            step={instrument.volume_step}
            value={volume}
            onChange={(e) => setVolume(e.target.value)}
          />
        </label>
        {orderType === 'limit' && (
          <label>
            Limit price
            <input type="number" step={10 ** -precision} value={limitPrice} onChange={(e) => setLimitPrice(e.target.value)} />
          </label>
        )}
        {orderType === 'stop' && (
          <label>
            Stop price
            <input type="number" step={10 ** -precision} value={stopPrice} onChange={(e) => setStopPrice(e.target.value)} />
          </label>
        )}
      </div>

      <div className="field-grid">
        <label>
          Stop loss
          <input type="number" step={10 ** -precision} value={stopLoss} onChange={(e) => setStopLoss(e.target.value)} />
        </label>
        <label>
          Take profit
          <input type="number" step={10 ** -precision} value={takeProfit} onChange={(e) => setTakeProfit(e.target.value)} />
        </label>
      </div>

      <label>
        Trailing stop distance (optional)
        <input
          type="number"
          min="0"
          step={10 ** -precision}
          placeholder="Not set"
          value={trailingStop}
          onChange={(e) => setTrailingStop(e.target.value)}
        />
      </label>

      <div className="ticket-estimates">
        <div>
          <small>Margin estimate</small>
          <b>{money(estMargin, account.currency)}</b>
        </div>
        <div>
          <small>Risk to stop</small>
          <b className={estRisk !== null && estRisk > account.equity * 0.02 ? 'neg' : ''}>
            {estRisk === null ? '—' : money(estRisk, account.currency)}
          </b>
        </div>
        <div>
          <small>Free margin</small>
          <b>{money(account.free_margin, account.currency)}</b>
        </div>
      </div>

      <div className="risk-hint">
        <b>Active rules:</b> stop loss required · risk ≤ {num(2, 0)}% per trade · daily loss ≤ {num(5, 0)}% · drawdown ≤{' '}
        {num(10, 0)}% · max 3 positions. Breaches are logged and blocking rules reject the order.
      </div>

      {error && <div className="inline-error">{error}</div>}

      <button className={`btn btn-block order-btn ${side}`} onClick={submit} disabled={busy || finished}>
        {finished ? 'Session finished' : busy ? 'Placing order…' : `${side === 'buy' ? 'Buy' : 'Sell'} ${volume || '0'} lots`}
      </button>
      <p className="ticket-note">
        Fills are simulated on the server. With OHLC data, if a bar touches both stop loss and take profit, stop loss is
        applied first and the position is marked ambiguous.
      </p>
    </section>
  );
}
