import { useEffect, useRef, useState } from 'react';
import {
  ColorType,
  CrosshairMode,
  createChart,
  type HistogramData,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from 'lightweight-charts';
import type { Candle, SessionState } from '../types';
import { price } from '../lib/format';
import { bollinger, ema, macd, rsi, sma, toLinePoints, vwap } from '../lib/indicators';

interface Props {
  state: SessionState;
  candles: Candle[];
  timeframe: string;
  onTimeframeChange: (timeframe: string) => void;
}

const TIMEFRAME_ORDER = ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'];
const TIMEFRAME_SECONDS: Record<string, number> = {
  M1: 60,
  M5: 300,
  M15: 900,
  M30: 1800,
  H1: 3600,
  H4: 14400,
  D1: 86400,
};

type Tool = 'none' | 'hline' | 'trend';
type SubPane = 'none' | 'rsi' | 'macd';
type Point = { time: number; price: number };
type Drawing =
  | { id: string; type: 'hline'; price: number }
  | { id: string; type: 'trend'; p1: Point; p2: Point };

function validTimeframes(base: string): string[] {
  const baseSeconds = TIMEFRAME_SECONDS[base];
  if (!baseSeconds) return [base];
  return TIMEFRAME_ORDER.filter((tf) => {
    const seconds = TIMEFRAME_SECONDS[tf];
    return seconds >= baseSeconds && seconds % baseSeconds === 0;
  });
}

function loadDrawings(sessionId: string): Drawing[] {
  try {
    const raw = window.localStorage.getItem(`sim-drawings-${sessionId}`);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed) ? (parsed as Drawing[]) : [];
  } catch {
    return [];
  }
}

export function ChartPanel({ state, candles, timeframe, onTimeframeChange }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const smaRef = useRef<ISeriesApi<'Line'> | null>(null);
  const emaRef = useRef<ISeriesApi<'Line'> | null>(null);
  const bbUpperRef = useRef<ISeriesApi<'Line'> | null>(null);
  const bbMiddleRef = useRef<ISeriesApi<'Line'> | null>(null);
  const bbLowerRef = useRef<ISeriesApi<'Line'> | null>(null);
  const vwapRef = useRef<ISeriesApi<'Line'> | null>(null);
  const rsiRef = useRef<ISeriesApi<'Line'> | null>(null);
  const macdRef = useRef<ISeriesApi<'Line'> | null>(null);
  const macdSignalRef = useRef<ISeriesApi<'Line'> | null>(null);
  const macdHistRef = useRef<ISeriesApi<'Histogram'> | null>(null);

  const [smaOn, setSmaOn] = useState(true);
  const [emaOn, setEmaOn] = useState(true);
  const [bbOn, setBbOn] = useState(false);
  const [vwapOn, setVwapOn] = useState(false);
  const [subPane, setSubPane] = useState<SubPane>('none');
  const [tool, setTool] = useState<Tool>('none');
  const [pendingPoint, setPendingPoint] = useState<Point | null>(null);
  const [drawings, setDrawings] = useState<Drawing[]>([]);
  const [, setDrawTick] = useState(0);

  const sessionId = state.session.id;
  const baseTimeframe = state.session.dataset.timeframe;
  const precision = state.session.instrument.price_precision;
  const minMove = 10 ** -precision;
  const timeframeOptions = validTimeframes(baseTimeframe);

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
    const overlayOptions = {
      priceScaleId: 'right',
      lineWidth: 1 as const,
      lastValueVisible: false,
      priceLineVisible: false,
      crosshairMarkerVisible: false,
      visible: false,
    };
    smaRef.current = chart.addLineSeries({ ...overlayOptions, color: '#4fd8ff' });
    emaRef.current = chart.addLineSeries({ ...overlayOptions, color: '#f2b84b' });
    bbUpperRef.current = chart.addLineSeries({ ...overlayOptions, color: 'rgba(79, 216, 255, 0.55)' });
    bbMiddleRef.current = chart.addLineSeries({ ...overlayOptions, color: 'rgba(143, 163, 199, 0.6)' });
    bbLowerRef.current = chart.addLineSeries({ ...overlayOptions, color: 'rgba(79, 216, 255, 0.55)' });
    vwapRef.current = chart.addLineSeries({ ...overlayOptions, color: '#d3bcff' });
    rsiRef.current = chart.addLineSeries({
      ...overlayOptions,
      priceScaleId: 'rsi',
      color: '#d3bcff',
    });
    macdRef.current = chart.addLineSeries({
      ...overlayOptions,
      priceScaleId: 'macd',
      color: '#4fd8ff',
    });
    macdSignalRef.current = chart.addLineSeries({
      ...overlayOptions,
      priceScaleId: 'macd',
      color: '#f2b84b',
    });
    macdHistRef.current = chart.addHistogramSeries({
      priceScaleId: 'macd',
      lastValueVisible: false,
      priceLineVisible: false,
      visible: false,
    });
    chart.priceScale('rsi').applyOptions({ scaleMargins: { top: 0.72, bottom: 0.02 } });
    chart.priceScale('macd').applyOptions({ scaleMargins: { top: 0.72, bottom: 0.02 } });
    chartRef.current = chart;
    seriesRef.current = series;

    const onRangeChange = () => setDrawTick((tick) => tick + 1);
    chart.timeScale().subscribeVisibleTimeRangeChange(onRangeChange);
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (!entry) return;
      const { width, height } = entry.contentRect;
      chart.applyOptions({ width: Math.max(200, width), height: Math.max(260, height) });
      setDrawTick((tick) => tick + 1);
    });
    observer.observe(containerRef.current);

    return () => {
      chart.timeScale().unsubscribeVisibleTimeRangeChange(onRangeChange);
      observer.disconnect();
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      smaRef.current = null;
      emaRef.current = null;
      bbUpperRef.current = null;
      bbMiddleRef.current = null;
      bbLowerRef.current = null;
      vwapRef.current = null;
      rsiRef.current = null;
      macdRef.current = null;
      macdSignalRef.current = null;
      macdHistRef.current = null;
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
    setDrawTick((tick) => tick + 1);
  }, [candles]);

  useEffect(() => {
    if (!chartRef.current) return;
    const chart = chartRef.current;
    const closes = candles.map((candle) => candle.close);
    const hasSubPane = subPane !== 'none';
    chart.priceScale('right').applyOptions({
      scaleMargins: hasSubPane ? { top: 0.05, bottom: 0.34 } : { top: 0.08, bottom: 0.08 },
    });

    if (smaRef.current) {
      smaRef.current.applyOptions({ visible: smaOn && candles.length > 0 });
      smaRef.current.setData(
        smaOn
          ? toLinePoints(candles, sma(closes, 20)).map((p) => ({ time: p.time as UTCTimestamp, value: p.value }))
          : [],
      );
    }
    if (emaRef.current) {
      emaRef.current.applyOptions({ visible: emaOn && candles.length > 0 });
      emaRef.current.setData(
        emaOn
          ? toLinePoints(candles, ema(closes, 50)).map((p) => ({ time: p.time as UTCTimestamp, value: p.value }))
          : [],
      );
    }
    if (bbOn) {
      const bands = bollinger(closes, 20, 2);
      const points = (values: (number | null)[]) =>
        toLinePoints(candles, values).map((p) => ({ time: p.time as UTCTimestamp, value: p.value }));
      bbUpperRef.current?.applyOptions({ visible: candles.length > 0 });
      bbMiddleRef.current?.applyOptions({ visible: candles.length > 0 });
      bbLowerRef.current?.applyOptions({ visible: candles.length > 0 });
      bbUpperRef.current?.setData(points(bands.upper));
      bbMiddleRef.current?.setData(points(bands.middle));
      bbLowerRef.current?.setData(points(bands.lower));
    } else {
      bbUpperRef.current?.applyOptions({ visible: false });
      bbMiddleRef.current?.applyOptions({ visible: false });
      bbLowerRef.current?.applyOptions({ visible: false });
      bbUpperRef.current?.setData([]);
      bbMiddleRef.current?.setData([]);
      bbLowerRef.current?.setData([]);
    }
    if (vwapRef.current) {
      vwapRef.current.applyOptions({ visible: vwapOn && candles.length > 0 });
      vwapRef.current.setData(
        vwapOn
          ? toLinePoints(candles, vwap(candles)).map((p) => ({ time: p.time as UTCTimestamp, value: p.value }))
          : [],
      );
    }

    if (rsiRef.current) {
      const showRsi = subPane === 'rsi' && candles.length > 0;
      rsiRef.current.applyOptions({ visible: showRsi });
      rsiRef.current.setData(
        showRsi
          ? toLinePoints(candles, rsi(closes, 14)).map((p) => ({ time: p.time as UTCTimestamp, value: p.value }))
          : [],
      );
    }
    if (macdRef.current && macdSignalRef.current && macdHistRef.current) {
      const showMacd = subPane === 'macd' && candles.length > 0;
      macdRef.current.applyOptions({ visible: showMacd });
      macdSignalRef.current.applyOptions({ visible: showMacd });
      macdHistRef.current.applyOptions({ visible: showMacd });
      if (showMacd) {
        const result = macd(closes, 12, 26, 9);
        const linePoints = (values: (number | null)[]) =>
          toLinePoints(candles, values).map((p) => ({ time: p.time as UTCTimestamp, value: p.value }));
        macdRef.current.setData(linePoints(result.macd));
        macdSignalRef.current.setData(linePoints(result.signal));
        const hist: HistogramData[] = [];
        for (let i = 0; i < candles.length; i += 1) {
          const value = result.histogram[i];
          if (value === null) continue;
          hist.push({
            time: candles[i].time as UTCTimestamp,
            value,
            color: value >= 0 ? 'rgba(2, 210, 160, 0.55)' : 'rgba(254, 56, 69, 0.55)',
          });
        }
        macdHistRef.current.setData(hist);
      } else {
        macdRef.current.setData([]);
        macdSignalRef.current.setData([]);
        macdHistRef.current.setData([]);
      }
    }
  }, [candles, smaOn, emaOn, bbOn, vwapOn, subPane]);

  useEffect(() => {
    setDrawings(loadDrawings(sessionId));
    setPendingPoint(null);
    setTool('none');
  }, [sessionId]);

  function updateDrawings(next: Drawing[]) {
    setDrawings(next);
    try {
      window.localStorage.setItem(`sim-drawings-${sessionId}`, JSON.stringify(next));
    } catch {
      // Storage can be unavailable; drawings still work for this session.
    }
  }

  function handleChartClick(event: React.MouseEvent<HTMLDivElement>) {
    if (tool === 'none' || !containerRef.current || !seriesRef.current || !chartRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    if (x < 0 || y < 0 || x > rect.width || y > rect.height) return;
    const priceAtPoint = seriesRef.current.coordinateToPrice(y);
    if (priceAtPoint === null || !Number.isFinite(priceAtPoint)) return;
    if (tool === 'hline') {
      updateDrawings([...drawings, { id: crypto.randomUUID(), type: 'hline', price: priceAtPoint }]);
      return;
    }
    const rawTime = chartRef.current.timeScale().coordinateToTime(x);
    if (typeof rawTime !== 'number') return;
    const point: Point = { time: rawTime, price: priceAtPoint };
    if (!pendingPoint) {
      setPendingPoint(point);
      return;
    }
    updateDrawings([...drawings, { id: crypto.randomUUID(), type: 'trend', p1: pendingPoint, p2: point }]);
    setPendingPoint(null);
  }

  const { quote, session } = state;
  const instrument = session.instrument;
  const drawWidth = containerRef.current?.clientWidth ?? 0;

  function renderDrawing(drawing: Drawing) {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series) return null;
    if (drawing.type === 'hline') {
      const y = series.priceToCoordinate(drawing.price);
      if (y === null) return null;
      return (
        <g key={drawing.id}>
          <line x1={0} x2={drawWidth} y1={y} y2={y} stroke="#f2b84b" strokeDasharray="6 4" />
          <text x={8} y={Math.max(12, y - 4)} fill="#f2b84b" fontSize={10}>
            {price(drawing.price, precision)}
          </text>
        </g>
      );
    }
    const x1 = chart.timeScale().timeToCoordinate(drawing.p1.time as UTCTimestamp);
    const y1 = series.priceToCoordinate(drawing.p1.price);
    const x2 = chart.timeScale().timeToCoordinate(drawing.p2.time as UTCTimestamp);
    const y2 = series.priceToCoordinate(drawing.p2.price);
    if (x1 === null || y1 === null || x2 === null || y2 === null) return null;
    return <line key={drawing.id} x1={x1} y1={y1} x2={x2} y2={y2} stroke="#4fd8ff" />;
  }

  let pendingMark: React.ReactNode = null;
  if (pendingPoint) {
    const chart = chartRef.current;
    const series = seriesRef.current;
    const x = chart?.timeScale().timeToCoordinate(pendingPoint.time as UTCTimestamp) ?? null;
    const y = series?.priceToCoordinate(pendingPoint.price) ?? null;
    if (x !== null && y !== null) {
      pendingMark = <circle cx={x} cy={y} r={4} fill="#d3bcff" />;
    }
  }

  return (
    <section className="panel chart-panel">
      <div className="chart-head">
        <div className="chart-title">
          <div className="instrument-name-row">
            <h2>{instrument.display_name}</h2>
            <span className={`badge ${instrument.market_class === 'synthetic' ? 'badge-synth' : 'badge-fx'}`}>
              {instrument.market_class}
            </span>
            <span className="badge badge-muted">{timeframe}</span>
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

      <div className="chart-toolbar" role="toolbar" aria-label="Chart controls">
        <div className="toolbar-group">
          <small>Timeframe</small>
          {timeframeOptions.map((option) => (
            <button
              key={option}
              className={`pill-btn ${timeframe === option ? 'active' : ''}`}
              onClick={() => onTimeframeChange(option)}
            >
              {option}
            </button>
          ))}
        </div>
        <div className="toolbar-group">
          <small>Overlays</small>
          <button className={`pill-btn ${smaOn ? 'active' : ''}`} onClick={() => setSmaOn((v) => !v)}>
            SMA 20
          </button>
          <button className={`pill-btn ${emaOn ? 'active' : ''}`} onClick={() => setEmaOn((v) => !v)}>
            EMA 50
          </button>
          <button className={`pill-btn ${bbOn ? 'active' : ''}`} onClick={() => setBbOn((v) => !v)}>
            Bollinger 20
          </button>
          <button className={`pill-btn ${vwapOn ? 'active' : ''}`} onClick={() => setVwapOn((v) => !v)}>
            VWAP
          </button>
        </div>
        <div className="toolbar-group">
          <small>Lower pane</small>
          {(['none', 'rsi', 'macd'] as const).map((pane) => (
            <button
              key={pane}
              className={`pill-btn ${subPane === pane ? 'active' : ''}`}
              onClick={() => setSubPane(pane)}
            >
              {pane === 'none' ? 'Off' : pane.toUpperCase()}
            </button>
          ))}
        </div>
        <div className="toolbar-group">
          <small>Draw</small>
          <button className={`pill-btn ${tool === 'none' ? 'active' : ''}`} onClick={() => { setTool('none'); setPendingPoint(null); }}>
            Cursor
          </button>
          <button className={`pill-btn ${tool === 'trend' ? 'active' : ''}`} onClick={() => { setTool('trend'); setPendingPoint(null); }}>
            Trend line
          </button>
          <button className={`pill-btn ${tool === 'hline' ? 'active' : ''}`} onClick={() => { setTool('hline'); setPendingPoint(null); }}>
            Horizontal
          </button>
          <button
            className="pill-btn"
            onClick={() => { updateDrawings([]); setPendingPoint(null); }}
            disabled={drawings.length === 0}
          >
            Clear
          </button>
        </div>
      </div>

      <div className={`chart-wrap ${tool !== 'none' ? 'drawing' : ''}`} onClick={handleChartClick}>
        <div ref={containerRef} className="chart-canvas" />
        <svg className="chart-drawings" aria-hidden="true">
          {drawings.map(renderDrawing)}
          {pendingMark}
        </svg>
        {tool !== 'none' && (
          <div className="drawing-hint">
            {tool === 'hline'
              ? 'Click the chart to place a horizontal line.'
              : pendingPoint
                ? 'Click a second point to finish the trend line.'
                : 'Click the first point of the trend line.'}
          </div>
        )}
        {candles.length === 0 && (
          <div className="chart-empty">
            <b>Waiting for the first completed bar</b>
            <span>The clock starts running when the session opens. Only closed bars are sent to the chart.</span>
          </div>
        )}
      </div>
      <div className="chart-foot">
        <span>
          <i className="dot dot-cyan" /> Only bars closed at or before the simulation clock are shown. Indicators use
          released bars only.
        </span>
        <span>{session.visible_bars} base bars released</span>
      </div>
      <div className="indicator-legend">
        <span><b>Indicators:</b> causal; each value uses current and past bars only.</span>
        {timeframe !== baseTimeframe && <span>Aggregated from {baseTimeframe}. Incomplete buckets are hidden.</span>}
      </div>
    </section>
  );
}
