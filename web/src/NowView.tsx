import { useState, type FormEvent } from "react";
import { api, type LiveState } from "./api";
import { Transcript } from "./Transcript";

export function NowView({ state }: { state: LiveState | null }) {
  if (state === null) return <div className="empty">Connecting to Rigsby…</div>;
  if (!state.live) {
    return (
      <div className="empty">
        <h2>Rigsby isn't listening</h2>
        <p>
          Start it with <code>rigsby start</code> to see what it's doing here.
          History and memory still work.
        </p>
      </div>
    );
  }
  const run = state.run;
  const busy = state.phase !== "idle";
  return (
    <div className="now">
      {state.panel && <PanelCard state={state} />}
      {state.waiting?.kind === "question" && <AnswerBox question={state.waiting.text} />}

      {run ? (
        <section className="card">
          <div className="card-head">
            <h2>{run.status === "running" ? "Working on" : "Last task"}</h2>
            {run.status === "running" && (
              <button className="danger" onClick={() => api.stop().catch(alertError)}>
                Stop
              </button>
            )}
          </div>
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
          />
        </section>
      ) : (
        <div className="empty small">
          <p>
            Nothing yet. Hold <kbd>{/Mac/i.test(navigator.userAgent) ? "control" : "Ctrl"}</kbd> and speak, tap it to type, or type below.
          </p>
        </div>
      )}

      <Composer disabled={busy} phase={state.phase} />
    </div>
  );
}

const TONE_LABEL: Record<string, string> = {
  listen: "Listening",
  busy: "Working",
  warn: "Needs you",
  ok: "Done",
  error: "Problem",
  info: "Rigsby",
};

/** The same panel the overlay shows, with working buttons. */
function PanelCard({ state }: { state: LiveState }) {
  const panel = state.panel!;
  const [pressing, setPressing] = useState<string | null>(null);
  return (
    <section className={`card panel tone-${panel.tone}`} aria-live="polite">
      <div className="panel-label">
        <span className="tone-dot" aria-hidden /> {TONE_LABEL[panel.tone] ?? "Rigsby"}
      </div>
      <h3>{panel.title}</h3>
      {panel.body && <p className="panel-body">{panel.body}</p>}
      {panel.buttons.length > 0 && (
        <div className="panel-buttons">
          {panel.buttons.map((b) => (
            <button
              key={b.id}
              className={b.primary ? "primary" : b.label === "Stop" || b.label === "Deny" ? "danger" : ""}
              disabled={pressing !== null}
              onClick={() => {
                setPressing(b.id);
                api.press(b.id).catch(alertError).finally(() => setPressing(null));
              }}
            >
              {b.label}
            </button>
          ))}
        </div>
      )}
    </section>
  );
}

function AnswerBox({ question }: { question: string }) {
  const [text, setText] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    api.answer(text).then(() => setText("")).catch(alertError);
  };
  return (
    <form className="card answer" onSubmit={submit}>
      <label htmlFor="answer">Answer Rigsby: {question}</label>
      <div className="row">
        <input id="answer" autoFocus value={text} onChange={(e) => setText(e.target.value)} placeholder="Type your answer" />
        <button className="primary" type="submit">
          Send
        </button>
      </div>
    </form>
  );
}

function Composer({ disabled, phase }: { disabled: boolean; phase?: string }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!text.trim()) return;
    setSending(true);
    api
      .start(text.trim())
      .then(() => setText(""))
      .catch(alertError)
      .finally(() => setSending(false));
  };
  const hint =
    phase === "listening" ? "Rigsby is listening…" : disabled ? "Rigsby is busy" : "Tell Rigsby what to do on your phone";
  return (
    <form className="composer" onSubmit={submit}>
      <input
        aria-label="Command"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={hint}
        disabled={disabled || sending}
      />
      <button className="primary" type="submit" disabled={disabled || sending || !text.trim()}>
        Run
      </button>
    </form>
  );
}

export function alertError(e: unknown): void {
  window.alert(e instanceof Error ? e.message : String(e));
}
