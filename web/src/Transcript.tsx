import { useState } from "react";
import { api, describeAction, type Step } from "./api";
import { CopyButton } from "./errors";
import { clockTime, duration } from "./hooks";

const SOURCE_LABEL: Record<string, string> = {
  voice: "Said",
  portal: "Typed here",
  typed: "Typed",
  trigger: "From a browser prompt",
  cli: "From the terminal",
};

export const STATUS_LABEL: Record<string, string> = {
  running: "Working",
  completed: "Done",
  failed: "Couldn't finish",
  cancelled: "Stopped",
  step_limit_reached: "Ran out of steps",
};

interface Props {
  runId: string | null;
  objective: string;
  source?: string;
  selectedText?: string | null;
  status: string;
  summary: string | null;
  steps: Step[];
  notes?: string[];
  startedAt: number;
  finishedAt: number | null;
  screenshots?: string[];
}

/** A run as a conversation: what you asked, what Rigsby did, and how it ended. */
export function Transcript(p: Props) {
  const shots = new Set(p.screenshots ?? []);
  const running = p.status === "running";
  return (
    <div className="transcript">
      <div className="msg user">
        <div className="meta">
          {SOURCE_LABEL[p.source ?? "cli"] ?? p.source} · {clockTime(p.startedAt)}
        </div>
        <div className="bubble">{p.objective}</div>
        {p.selectedText && (
          <blockquote className="selection" title="Text you had selected">
            {p.selectedText}
          </blockquote>
        )}
      </div>

      {p.steps.length > 0 && (
        <ol className="steps">
          {p.steps.map((s) => (
            <StepRow
              key={s.index}
              step={s}
              shot={p.runId && shots.has(shotName(s.index)) ? api.screenshotUrl(p.runId, shotName(s.index)) : null}
            />
          ))}
        </ol>
      )}

      {running ? (
        <div className="msg rigsby">
          <div className="bubble pending">
            <span className="spinner" aria-hidden /> Working… {duration(p.startedAt, null)}
          </div>
        </div>
      ) : (
        <div className="msg rigsby">
          <div className="meta">
            Rigsby · {STATUS_LABEL[p.status] ?? p.status}
            {p.finishedAt ? ` · took ${duration(p.startedAt, p.finishedAt)}` : ""}
          </div>
          <div className={`bubble status-${p.status}`}>{p.summary || STATUS_LABEL[p.status] || p.status}</div>
          {(p.status === "failed" || p.status === "step_limit_reached") && p.summary && <CopyButton text={p.summary} />}
        </div>
      )}
    </div>
  );
}

function shotName(index: number): string {
  return `step_${String(index).padStart(2, "0")}.png`;
}

function StepRow({ step, shot }: { step: Step; shot: string | null }) {
  const [open, setOpen] = useState(false);
  const r = step.result;
  const state = r === null ? "pending" : r.ok ? "ok" : "failed";
  const terminal = step.action.type === "done" || step.action.type === "fail";
  if (terminal) return null; // shown as Rigsby's final message
  return (
    <li className={`step ${state}`}>
      <button className="step-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="step-dot" aria-hidden />
        <span className="step-n">{step.index}</span>
        <span className="step-action">{describeAction(step.action)}</span>
        {step.sensitive && <span className="tag warn">{r === null ? "awaiting approval" : "needed approval"}</span>}
        {state === "failed" && <span className="tag error">failed</span>}
      </button>
      {open && (
        <div className="step-body">
          {step.screen_summary && (
            <p>
              <b>Saw:</b> {step.screen_summary}
            </p>
          )}
          {step.progress && (
            <p>
              <b>Why:</b> {step.progress}
            </p>
          )}
          {r?.message && (
            <p>
              <b>Result:</b> {r.message} {state === "failed" && <CopyButton text={r.message} />}
            </p>
          )}
          {step.foreground_package && <p className="muted">App: {step.foreground_package}</p>}
          {shot && (
            <a href={shot} target="_blank" rel="noreferrer">
              <img className="shot" src={shot} alt={`Phone screen at step ${step.index}`} loading="lazy" />
            </a>
          )}
        </div>
      )}
    </li>
  );
}
