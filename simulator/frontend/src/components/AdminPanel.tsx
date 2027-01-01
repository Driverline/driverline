import { useEffect, useState } from 'react';
import type { AdminDataset, Instrument } from '../types';
import { ApiError, api } from '../lib/api';
import { shortTime } from '../lib/format';

interface Props {
  instruments: Instrument[];
  onClose: () => void;
  onImported: () => Promise<void>;
}

const SOURCE_TYPES = ['broker_export', 'deriv_history', 'imported'];
const TIMEFRAMES = ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'];

export function AdminPanel({ instruments, onClose, onImported }: Props) {
  const [datasets, setDatasets] = useState<AdminDataset[]>([]);
  const [instrumentKey, setInstrumentKey] = useState('eurusd');
  const [timeframe, setTimeframe] = useState('M1');
  const [version, setVersion] = useState('');
  const [sourceType, setSourceType] = useState('broker_export');
  const [sourceLabel, setSourceLabel] = useState('');
  const [checksum, setChecksum] = useState('');
  const [csvText, setCsvText] = useState('');
  const [fileName, setFileName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  async function loadList() {
    try {
      setDatasets(await api.adminDatasets());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not load datasets.');
    }
  }

  useEffect(() => {
    void loadList();
  }, []);

  async function handleFile(file: File | null) {
    if (!file) return;
    if (file.size > 20_000_000) {
      setError('File is larger than 20 MB. Split it before upload.');
      return;
    }
    setFileName(file.name);
    setCsvText(await file.text());
    if (!sourceLabel.trim()) setSourceLabel(file.name);
    setError(null);
  }

  async function submit() {
    setError(null);
    setMessage(null);
    if (!version.trim() || !sourceLabel.trim() || !csvText.trim()) {
      setError('Version, source label, and CSV file are required.');
      return;
    }
    setBusy(true);
    try {
      const result = await api.importDataset({
        instrument_key: instrumentKey,
        timeframe,
        version: version.trim(),
        source_type: sourceType,
        source_label: sourceLabel.trim(),
        csv_text: csvText,
        checksum: checksum.trim() || null,
      });
      setMessage(
        `Imported ${result.dataset.instrument_key.toUpperCase()} ${result.dataset.timeframe} ${result.dataset.version} (${result.dataset.row_count} bars).`,
      );
      setVersion('');
      setChecksum('');
      setCsvText('');
      setFileName('');
      setSourceLabel('');
      await loadList();
      await onImported();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Import failed.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel admin-panel">
      <div className="panel-heading">
        <h3>Data admin · immutable dataset import</h3>
        <button className="btn btn-small btn-ghost" onClick={onClose}>
          Close
        </button>
      </div>
      <p className="admin-note">
        Import validated OHLC CSV for a pilot instrument. Validation is all-or-nothing. Dataset versions are
        immutable. Imported data is stored in the simulator database and is labelled with the source type and label
        you enter. Review the source and the market closure calendar before import.
      </p>

      <div className="admin-form">
        <label>
          Instrument
          <select value={instrumentKey} onChange={(e) => setInstrumentKey(e.target.value)}>
            {instruments.map((instrument) => (
              <option key={instrument.key} value={instrument.key}>
                {instrument.display_name} ({instrument.key})
              </option>
            ))}
          </select>
        </label>
        <label>
          Timeframe
          <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
            {TIMEFRAMES.map((tf) => (
              <option key={tf} value={tf}>
                {tf}
              </option>
            ))}
          </select>
        </label>
        <label>
          Source type
          <select value={sourceType} onChange={(e) => setSourceType(e.target.value)}>
            {SOURCE_TYPES.map((type) => (
              <option key={type} value={type}>
                {type}
              </option>
            ))}
          </select>
        </label>
        <label>
          Version (immutable)
          <input
            value={version}
            maxLength={64}
            placeholder="pilot-eurusd-m1-2025w02-v1"
            onChange={(e) => setVersion(e.target.value)}
          />
        </label>
        <label>
          Source label
          <input
            value={sourceLabel}
            maxLength={255}
            placeholder="Deriv EURUSD M1 export"
            onChange={(e) => setSourceLabel(e.target.value)}
          />
        </label>
        <label>
          Expected SHA-256 (optional)
          <input value={checksum} maxLength={64} onChange={(e) => setChecksum(e.target.value)} />
        </label>
        <label className="admin-file">
          CSV file
          <input
            type="file"
            accept=".csv,text/csv"
            onChange={(e) => void handleFile(e.target.files?.[0] ?? null)}
          />
          {fileName && <small>{fileName} · {csvText.length.toLocaleString()} characters read</small>}
        </label>
      </div>

      {error && <div className="inline-error">{error}</div>}
      {message && <div className="admin-ok">{message}</div>}

      <div className="admin-actions">
        <button className="btn btn-primary" onClick={submit} disabled={busy}>
          {busy ? 'Validating and importing…' : 'Validate and import dataset'}
        </button>
      </div>

      <div className="table-scroll admin-table">
        <table>
          <thead>
            <tr>
              <th>Instrument</th>
              <th>TF</th>
              <th>Version</th>
              <th>Source</th>
              <th>Bars</th>
              <th>Loaded</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {datasets.map((dataset) => (
              <tr key={dataset.id}>
                <td>{dataset.display_name}</td>
                <td>{dataset.timeframe}</td>
                <td>{dataset.version}</td>
                <td>
                  {dataset.source_type}
                  <div className="cell-note">{dataset.source_label}</div>
                </td>
                <td>{dataset.row_count.toLocaleString()}</td>
                <td>{shortTime(dataset.created_at)}</td>
                <td>
                  {dataset.is_latest && <span className="status-tag status-filled">latest</span>}{' '}
                  <span className="status-tag">{dataset.validation_state}</span>
                </td>
              </tr>
            ))}
            {datasets.length === 0 && (
              <tr>
                <td colSpan={7}>No datasets listed.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
