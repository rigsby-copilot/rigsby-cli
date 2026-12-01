import { useEffect, useMemo, useState } from "react";
import { api, type RunDetail, type RunSummary } from "./api";
import { ErrorText } from "./errors";
import { timeAgo } from "./hooks";
import { STATUS_LABEL, Transcript } from "./Transcript";

export function HistoryView({ selected, onSelect, refreshKey }: {
  selected: string | null;
  onSelect: (id: string) => void;
  refreshKey: string;
}) {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");

  useEffect(() => {
    api.runs().then(setRuns, (e: Error) => setError(e.message));
  }, [refreshKey]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!runs || !q) return runs ?? [];
    return runs.filter((r) =>
      [r.objective, r.summary, r.selected_text].some((t) => t?.toLowerCase().includes(q)),
    );
  }, [runs, query]);

  const current = selected ?? shown[0]?.id ?? null;

  return (
    <div className="history">
      <aside className="run-list">
        <input
          className="search"
          type="search"
          placeholder="Search history"
          aria-label="Search history"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        {error && <ErrorText text={error} />}
        {runs === null && !error && <p className="muted pad">Loading…</p>}
        {runs?.length === 0 && <p className="muted pad">No runs yet.</p>}
        <ul>
          {shown.map((r) => (
            <li key={r.id}>
              <button className={`run-item ${r.id === current ? "active" : ""}`} onClick={() => onSelect(r.id)}>
                <span className={`status-dot status-${r.status}`} title={STATUS_LABEL[r.status] ?? r.status} />
                <span className="run-text">
                  <span className="run-objective">{r.objective}</span>
                  <span className="run-meta">
                    {timeAgo(r.started_at)} · {r.step_count} step{r.step_count === 1 ? "" : "s"}
                    {r.selected_text ? " · with selection" : ""}
                  </span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      </aside>
      <section className="run-detail">{current ? <RunDetailView id={current} refreshKey={refreshKey} /> : null}</section>
    </div>
  );
}

function RunDetailView({ id, refreshKey }: { id: string; refreshKey: string }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setError(null);
    api.run(id).then(setRun, (e: Error) => setError(e.message));
  }, [id, refreshKey]);
  if (error) return <ErrorText text={error} />;
  if (!run || run.id !== id) return <p className="muted pad">Loading…</p>;
  return (
    <div className="card">
      <Transcript
        runId={run.id}
        objective={run.objective}
        source={run.source}
        selectedText={run.selected_text}
        status={run.status}
        summary={run.summary}
        steps={run.steps}
        notes={run.notes}
        startedAt={run.started_at}
        finishedAt={run.finished_at}
        screenshots={run.screenshots}
      />
      {run.memory && (
        <details className="run-memory">
          <summary className="muted">Memory notes in effect</summary>
          <pre>{run.memory}</pre>
        </details>
      )}
      <p className="muted run-id">Run log: {run.id}</p>
    </div>
  );
}
