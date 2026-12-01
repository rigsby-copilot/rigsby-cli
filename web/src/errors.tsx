import { useEffect, useState } from "react";

/** Copies this text; says how it went on the button for a moment. */
export function CopyButton({ text, label = "Copy error" }: { text: string; label?: string }) {
  const [state, setState] = useState<"" | "Copied" | "Couldn't copy">("");
  useEffect(() => {
    if (!state) return;
    const timer = window.setTimeout(() => setState(""), 1500);
    return () => window.clearTimeout(timer);
  }, [state]);
  return (
    <button
      type="button"
      className="copy-error"
      onClick={() => copyText(text).then((ok) => setState(ok ? "Copied" : "Couldn't copy"))}
    >
      <span aria-live="polite">{state || label}</span>
    </button>
  );
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** An error, with a button that copies it. */
export function ErrorText({ text }: { text: string }) {
  return (
    <div className="error-text" role="alert">
      <span>{text}</span> <CopyButton text={text} />
    </div>
  );
}

/** What a form is doing ("Saving…") or, for an Error, what went wrong. */
export type Status = string | Error | null;

export function StatusText({ status }: { status: Status }) {
  if (!status) return null;
  return status instanceof Error ? <ErrorText text={status.message} /> : <span className="muted">{status}</span>;
}

let show: ((message: string) => void) | null = null;

/** Shows an error over the page until it's dismissed (an alert box's text can't be copied). */
export function alertError(e: unknown): void {
  const message = e instanceof Error ? e.message : String(e);
  if (show) show(message);
  else window.alert(message);
}

export function ErrorToast() {
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    show = setMessage;
    return () => {
      show = null;
    };
  }, []);
  if (message === null) return null;
  return (
    <div className="card error-toast" role="alert">
      <span>{message}</span>
      <div className="row">
        <CopyButton text={message} />
        <button type="button" onClick={() => setMessage(null)}>
          Dismiss
        </button>
      </div>
    </div>
  );
}
