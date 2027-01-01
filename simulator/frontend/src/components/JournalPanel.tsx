import { useEffect, useState } from 'react';
import type { JournalEntry } from '../types';
import { ApiError, api } from '../lib/api';

interface Props {
  sessionId: string;
}

export function JournalPanel({ sessionId }: Props) {
  const [entries, setEntries] = useState<JournalEntry[]>([]);
  const [entryType, setEntryType] = useState('note');
  const [content, setContent] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    try {
      setEntries(await api.journalEntries(sessionId));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not load journal.');
    }
  }

  useEffect(() => {
    void load();
  }, [sessionId]);

  async function add() {
    if (!content.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await api.createJournalEntry(sessionId, { entry_type: entryType, content: content.trim() });
      setContent('');
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save journal entry.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel journal-panel">
      <div className="panel-heading">
        <h3>Journal</h3>
      </div>
      {error && <div className="inline-error">{error}</div>}
      <div className="admin-form">
        <label>
          Type
          <select value={entryType} onChange={(e) => setEntryType(e.target.value)}>
            <option value="note">note</option>
            <option value="trade_review">trade review</option>
            <option value="lesson">lesson</option>
          </select>
        </label>
        <label>
          Entry
          <textarea value={content} maxLength={8000} onChange={(e) => setContent(e.target.value)} />
        </label>
        <button className="btn btn-small btn-primary" onClick={add} disabled={busy || !content.trim()}>
          Add entry
        </button>
      </div>
      <div className="journal-list">
        {entries.map((entry) => (
          <div key={entry.id} className="journal-entry">
            <small>
              {entry.entry_type} · {new Date(entry.created_at).toLocaleString()}
            </small>
            <p>{entry.content}</p>
          </div>
        ))}
        {entries.length === 0 && <p className="panel-footnote">No journal entries yet.</p>}
      </div>
    </section>
  );
}
