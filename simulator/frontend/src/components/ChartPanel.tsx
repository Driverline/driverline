import { useEffect, useRef } from 'react';
import {
  ColorType,
  CrosshairMode,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from 'lightweight-charts';
import type { Candle, SessionState } from '../types';
import { price } from '../lib/format';

interface Props {
  state: SessionState;
  candles: Candle[];
}

export function ChartPanel({ state, candles }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const sessionId = state.session.id;
  const precision = state.session.instrument.price_precision;
  const minMove = 10 ** -precision;

  useEffect(() => {
    if (!containerRef.current) return;
    const chart = createChart(containerRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: '#8fa3c7',
        fontFamily: 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(18, 48, 107, 0.35)' },
        horzLines: { color: 'rgba(18, 48, 107, 0.35)' },
      },
      rightPriceScale: {
        borderColor: '#12306b',
        scaleMargins: { top: 0.08, bottom: 0.08 },
      },
      timeScale: {
        borderColor: '#12306b',
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 4,
        barSpacing: 6,
        minBarSpacing: 1,
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: 'rgba(79, 216, 255, 0.45)', width: 1, style: 2, labelBackgroundColor: '#0a1b42' },
        horzLine: { color: 'rgba(79, 216, 255, 0.45)', width: 1, style: 2, labelBackgroundColor: '#0a1b42' },
      },
      handleScale: { axisPressedMouseMove: true },
      localization: {
        priceFormatter: (value: number) => value.toFixed(precision),
      },
    });
    const series = chart.addCandlestickSeries({
      upColor: '#02d2a0',
      downColor: '#fe3845',
      borderVisible: false,
      wickUpColor: '#02d2a0',
      wickDownColor: '#fe3845',
      priceFormat: { type: 'price', precision, minMove },
    });
    chartRef.current = chart;
    seriesRef.current = series;

    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (!entry) return;
      const { width, height } = entry.contentRect;
      chart.applyOptions({ width: Math.max(200, width), height: Math.max(260, height) });
    });
    observer.observe(containerRef.current);

    return () => {
      observer.disconnect();
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
    // Chart instance is tied to the container only. Data and precision are updated below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    seriesRef.current?.setData([]);
  }, [sessionId]);

  useEffect(() => {
    if (!seriesRef.current) return;
    seriesRef.current.applyOptions({
      priceFormat: { type: 'price', precision, minMove },
    });
    chartRef.current?.applyOptions({
      localization: { priceFormatter: (value: number) => value.toFixed(precision) },
    });
  }, [precision, minMove]);

  useEffect(() => {
    if (!seriesRef.current) return;
    seriesRef.current.setData(
      candles.map((candle) => ({
        time: candle.time as UTCTimestamp,
        open: candle.open,
        high: candle.high,
        low: candle.low,
        close: candle.close,
      })),
    );
    if (candles.length > 0) {
      chartRef.current?.timeScale().scrollToRealTime();
    }
  }, [candles]);

  const { quote, session } = state;
  const instrument = session.instrument;

  return (
    <section className="panel chart-panel">
      <div className="chart-head">
        <div className="chart-title">
          <div className="instrument-name-row">
            <h2>{instrument.display_name}</h2>
            <span className={`badge ${instrument.market_class === 'synthetic' ? 'badge-synth' : 'badge-fx'}`}>
              {instrument.market_class}
            </span>
            <span className="badge badge-muted">{session.dataset.timeframe}</span>
            {session.dataset.source_type === 'sample' && <span className="badge badge-warn">Sample data</span>}
          </div>
          <span className="chart-sub">
            {instrument.deriv_symbol} · {instrument.key} · {session.dataset.source_label}
          </span>
        </div>
        <div className="quote-strip">
          <div className="quote-cell">
            <small>Bid</small>
            <b>{price(quote.bid, precision)}</b>
          </div>
          <div className="quote-cell">
            <small>Ask</small>
            <b>{price(quote.ask, precision)}</b>
          </div>
          <div className="quote-cell">
            <small>Spread</small>
            <b>{price(quote.spread, precision)}</b>
          </div>
        </div>
      </div>
      <div className="chart-wrap">
        <div ref={containerRef} className="chart-canvas" />
        {candles.length === 0 && (
          <div className="chart-empty">
            <b>Waiting for the first completed bar</b>
            <span>The clock starts running when the session opens. Only closed bars are sent to the chart.</span>
          </div>
        )}
      </div>
      <div className="chart-foot">
        <span>
          <i className="dot dot-cyan" /> Only bars closed at or before the simulation clock are shown.
        </span>
        <span>{session.visible_bars} bars released</span>
      </div>
    </section>
  );
}
