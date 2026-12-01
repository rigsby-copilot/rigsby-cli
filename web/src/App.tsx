import { useEffect } from "react";
import type { LiveState } from "./api";
import { ErrorToast } from "./errors";
import { HistoryView } from "./HistoryView";
import { JobsView } from "./JobsView";
import { useLiveState, usePresence, useRoute } from "./hooks";
import { MemoryView } from "./MemoryView";
import { NowView } from "./NowView";
import { RoomsView } from "./RoomsView";

const TABS = [
  { id: "now", label: "Now" },
  { id: "history", label: "History" },
  { id: "jobs", label: "Jobs" },
  { id: "memory", label: "Memory" },
  { id: "rooms", label: "Rooms" },
];

export function App() {
  const state = useLiveState();
  const [route, go] = useRoute();
  const tab = TABS.some((t) => t.id === route[0]) ? route[0] : "now";
  usePresence(Boolean(state?.live));

  const status = statusOf(state);
  useEffect(() => {
    document.title = status.label === "Idle" ? "Rigsby" : `${status.label} · Rigsby`;
  }, [status.label]);

  // Reload history when a run starts or finishes.
  const refreshKey = `${state?.run?.started_at ?? ""}-${state?.run?.status ?? ""}`;

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <span className="logo" aria-hidden />
          Rigsby
        </div>
        <nav aria-label="Sections">
          {TABS.map((t) => (
            <a key={t.id} href={`#/${t.id}`} className={tab === t.id ? "active" : ""} aria-current={tab === t.id}>
              {t.label}
              {t.id === "now" && status.attention && <span className="badge" aria-label="needs you" />}
            </a>
          ))}
        </nav>
        <div className={`pill ${status.kind}`} role="status">
          <span className="pill-dot" aria-hidden />
          {status.label}
        </div>
      </header>
      <main>
        {tab === "now" && <NowView state={state} />}
        {tab === "history" && (
          <HistoryView selected={route[1] ?? null} onSelect={(id) => go(`history/${id}`)} refreshKey={refreshKey} />
        )}
        {tab === "jobs" && <JobsView reloadKey={String(state?.jobs_version ?? 0)} />}
        {tab === "memory" && <MemoryView />}
        {tab === "rooms" && <RoomsView selected={route[1] ?? null} onSelect={(id) => go(id ? `rooms/${id}` : "rooms")} />}
      </main>
      <ErrorToast />
      {state?.live && (
        <footer className="foot muted">The on-screen panel stays hidden while this tab is in front.</footer>
      )}
    </div>
  );
}

function statusOf(state: LiveState | null): { label: string; kind: string; attention: boolean } {
  if (state === null) return { label: "Connecting", kind: "off", attention: false };
  if (!state.live) return { label: "Not running", kind: "off", attention: false };
  if (state.waiting) return { label: "Needs you", kind: "warn", attention: true };
  switch (state.phase) {
    case "listening":
      return { label: "Listening", kind: "listen", attention: false };
    case "transcribing":
      return { label: "Transcribing", kind: "busy", attention: false };
    case "running":
      return { label: "Working", kind: "busy", attention: false };
    default:
      return { label: "Idle", kind: "ok", attention: false };
  }
}
