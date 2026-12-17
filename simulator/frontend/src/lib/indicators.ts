import type { Candle } from '../types';

export function sma(values: number[], period: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (period <= 0) return out;
  let sum = 0;
  for (let i = 0; i < values.length; i += 1) {
    sum += values[i];
    if (i >= period) sum -= values[i - period];
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

export function ema(values: number[], period: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (period <= 0 || values.length < period) return out;
  const k = 2 / (period + 1);
  let seed = 0;
  for (let i = 0; i < period; i += 1) seed += values[i];
  let prev = seed / period;
  out[period - 1] = prev;
  for (let i = period; i < values.length; i += 1) {
    prev = values[i] * k + prev * (1 - k);
    out[i] = prev;
  }
  return out;
}

export function rsi(values: number[], period = 14): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (period <= 0 || values.length <= period) return out;
  let gain = 0;
  let loss = 0;
  for (let i = 1; i <= period; i += 1) {
    const change = values[i] - values[i - 1];
    if (change >= 0) gain += change;
    else loss -= change;
  }
  let avgGain = gain / period;
  let avgLoss = loss / period;
  out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  for (let i = period + 1; i < values.length; i += 1) {
    const change = values[i] - values[i - 1];
    const up = change > 0 ? change : 0;
    const down = change < 0 ? -change : 0;
    avgGain = (avgGain * (period - 1) + up) / period;
    avgLoss = (avgLoss * (period - 1) + down) / period;
    out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  }
  return out;
}

export function bollinger(
  values: number[],
  period = 20,
  multiplier = 2,
): { upper: (number | null)[]; middle: (number | null)[]; lower: (number | null)[] } {
  const middle = sma(values, period);
  const upper: (number | null)[] = new Array(values.length).fill(null);
  const lower: (number | null)[] = new Array(values.length).fill(null);
  for (let i = period - 1; i < values.length; i += 1) {
    let variance = 0;
    const mean = middle[i] as number;
    for (let j = i - period + 1; j <= i; j += 1) {
      variance += (values[j] - mean) ** 2;
    }
    const sd = Math.sqrt(variance / period);
    upper[i] = mean + multiplier * sd;
    lower[i] = mean - multiplier * sd;
  }
  return { upper, middle, lower };
}

export function macd(
  values: number[],
  fast = 12,
  slow = 26,
  signalPeriod = 9,
): { macd: (number | null)[]; signal: (number | null)[]; histogram: (number | null)[] } {
  const fastLine = ema(values, fast);
  const slowLine = ema(values, slow);
  const macdLine: (number | null)[] = values.map((_, i) => {
    const f = fastLine[i];
    const s = slowLine[i];
    return f !== null && s !== null ? f - s : null;
  });
  const firstIndex = macdLine.findIndex((value) => value !== null);
  const signal: (number | null)[] = new Array(values.length).fill(null);
  if (firstIndex >= 0) {
    const compact = macdLine.slice(firstIndex) as number[];
    const signalCompact = ema(compact, signalPeriod);
    for (let i = 0; i < signalCompact.length; i += 1) {
      signal[firstIndex + i] = signalCompact[i];
    }
  }
  const histogram: (number | null)[] = values.map((_, i) => {
    const m = macdLine[i];
    const s = signal[i];
    return m !== null && s !== null ? m - s : null;
  });
  return { macd: macdLine, signal, histogram };
}

export function vwap(candles: Candle[]): (number | null)[] {
  const out: (number | null)[] = new Array(candles.length).fill(null);
  let day = '';
  let cumulative = 0;
  let volume = 0;
  for (let i = 0; i < candles.length; i += 1) {
    const candle = candles[i];
    const currentDay = new Date(candle.time * 1000).toISOString().slice(0, 10);
    if (currentDay !== day) {
      day = currentDay;
      cumulative = 0;
      volume = 0;
    }
    const typical = (candle.high + candle.low + candle.close) / 3;
    const barVolume = Math.max(1, candle.high - candle.low);
    cumulative += typical * barVolume;
    volume += barVolume;
    out[i] = cumulative / volume;
  }
  return out;
}

export function toLinePoints(
  candles: Candle[],
  values: (number | null)[],
): { time: number; value: number }[] {
  const points: { time: number; value: number }[] = [];
  for (let i = 0; i < candles.length; i += 1) {
    const value = values[i];
    if (value !== null && Number.isFinite(value)) {
      points.push({ time: candles[i].time, value });
    }
  }
  return points;
}
