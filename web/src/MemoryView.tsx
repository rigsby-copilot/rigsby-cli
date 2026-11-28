import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api } from "./api";

export function MemoryView() {
  const [saved, setSaved] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [path, setPath] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    api.memory().then(
      (m) => {
        setSaved(m.text);
        setText(m.text);
        setPath(m.path);
      },
      (e: Error) => setStatus(e.message),
    );
  }, []);
  useEffect(load, [load]);

  const dirty = saved !== null && text !== saved;

  // Stay in sync with the file (notes added by voice, edits in another editor) while not editing.
  useEffect(() => {
    if (dirty) return;
    const refresh = () =>
      api.memory().then((m) => {
        setSaved((prev) => (prev === m.text ? prev : m.text));
        setText((prev) => (prev === m.text ? prev : m.text));
      }, () => undefined);
    const timer = window.setInterval(refresh, 3000);
    window.addEventListener("focus", refresh);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [dirty]);

  const save = useCallback(
    (value: string, base: string) => {
      setStatus("Saving…");
      api.saveMemory(value, base).then(
        (m) => {
          setSaved(m.text);
          setText(m.text);
          setStatus("Saved. Rigsby uses it from the next step.");
          window.setTimeout(() => setStatus(null), 2500);
        },
        (e: Error) => setStatus(`Not saved: ${e.message} Copy your edits, then press Discard to load the latest.`),
      );
    },
    [],
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "s") {
        e.preventDefault();
        if (dirty && saved !== null) save(text, saved);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dirty, save, text, saved]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const addNote = (e: FormEvent) => {
    e.preventDefault();
    const clean = note.replace(/\s+/g, " ").trim();
    if (!clean) return;
    // Append to the file as it is now, so a note added meanwhile is never lost.
    api.memory().then((m) => {
      const base = m.text && !m.text.endsWith("\n") ? m.text + "\n" : m.text;
      save(`${base}- ${clean}\n`, m.text);
      setNote("");
    }, (e: Error) => setStatus(e.message));
  };

  const count = text.split("\n").filter((l) => /^- \S/.test(l)).length;

  return (
    <div className="memory">
      <section className="card">
        <div className="card-head">
          <div>
            <h2>Memory</h2>
            <p className="muted">
              Notes Rigsby follows on every run. Say “remember …” to add one by voice, or edit them here. {count} note
              {count === 1 ? "" : "s"}.
            </p>
          </div>
        </div>

        <form className="row add-note" onSubmit={addNote}>
          <input
            aria-label="New note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Add a note, e.g. Slack: send DMs from the Acme workspace"
            disabled={dirty}
            title={dirty ? "Save or discard your edits first" : undefined}
          />
          <button type="submit" disabled={!note.trim() || dirty}>
            Add
          </button>
        </form>

        <textarea
          aria-label="Memory file"
          className="memory-text"
          spellCheck
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={"- Slack: send DMs from the Acme workspace, not personal\n- Blinkit: pick the cheapest Coca-Cola can"}
          disabled={saved === null}
        />

        <div className="memory-foot">
          <span className="muted">
            {path}
            {status ? ` · ${status}` : dirty ? " · Unsaved changes" : ""}
          </span>
          <div className="row">
            <button disabled={!dirty} onClick={() => { setStatus(null); load(); }}>
              Discard
            </button>
            <button className="primary" disabled={!dirty} onClick={() => saved !== null && save(text, saved)}>
              Save
            </button>
          </div>
        </div>
        <p className="muted small-print">
          Each run sends these notes to Claude along with your command. Don't put passwords or other secrets here.
        </p>
      </section>
    </div>
  );
}
