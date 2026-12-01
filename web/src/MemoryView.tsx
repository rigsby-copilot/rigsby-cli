import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type MemoryConflict } from "./api";
import { StatusText, type Status } from "./errors";

const MARKERS = /^(<<<<<<<|\|\|\|\|\|\|\||=======|>>>>>>>)/m;

const MEMORY_CONFLICT = {
  title: "Memory conflict",
  description:
    "Two of your devices changed the same notes differently. Nothing has been lost: both versions are below. " +
    "Edit the text to keep, then save. It's saved as a merge of both histories and shared with your other devices.",
};

/** Shown instead of the editor while a sync waits for the user: both versions, and the text to keep.
 *  Used for memory.md and for a room's collaboration.md (RoomsView). */
export function ConflictResolver({
  onResolved,
  load = api.memoryConflict,
  resolve: save = api.resolveMemory,
  title = MEMORY_CONFLICT.title,
  description = MEMORY_CONFLICT.description,
}: {
  onResolved: () => void;
  load?: () => Promise<MemoryConflict>;
  resolve?: (text: string) => Promise<unknown>;
  title?: string;
  description?: string;
}) {
  const [conflict, setConflict] = useState<MemoryConflict | null>(null);
  const [text, setText] = useState("");
  const [status, setStatus] = useState<Status>(null);

  useEffect(() => {
    load().then(
      (c) => {
        setConflict(c);
        setText(c.merged);
      },
      (e: Error) => setStatus(e),
    );
  }, [load]);

  const markers = MARKERS.test(text);
  const resolve = () => {
    setStatus("Saving…");
    save(text).then(onResolved, (e: Error) => setStatus(new Error(`Not saved: ${e.message}`)));
  };

  return (
    <section className="card conflict">
      <div className="card-head">
        <div>
          <h2>{title}</h2>
          <p className="muted">{description}</p>
        </div>
      </div>
      {conflict && (
        <div className="conflict-sides">
          <div>
            <h3>This device</h3>
            <pre>{conflict.ours || "(empty)"}</pre>
          </div>
          <div>
            <h3>Other device</h3>
            <pre>{conflict.theirs || "(empty)"}</pre>
          </div>
        </div>
      )}
      <h3>Keep</h3>
      <textarea
        aria-label="Resolved memory"
        className="memory-text"
        spellCheck
        value={text}
        onChange={(e) => setText(e.target.value)}
        disabled={conflict === null}
      />
      <div className="memory-foot">
        <span className="muted">
          {(status instanceof Error ? <StatusText status={status} /> : status) ??
            (markers
              ? "Remove the <<<<<<< ||||||| ======= >>>>>>> marker lines, keeping the notes you want."
              : "Ready to save.")}
        </span>
        <div className="row">
          <button onClick={() => conflict && setText(conflict.ours)} disabled={!conflict}>
            Use this device's
          </button>
          <button onClick={() => conflict && setText(conflict.theirs)} disabled={!conflict}>
            Use the other's
          </button>
          <button className="primary" onClick={resolve} disabled={!conflict || markers}>
            Save resolution
          </button>
        </div>
      </div>
    </section>
  );
}

export function MemoryView() {
  const [saved, setSaved] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [path, setPath] = useState("");
  const [status, setStatus] = useState<Status>(null);
  const [note, setNote] = useState("");
  const [conflict, setConflict] = useState(false);

  const load = useCallback(() => {
    api.memory().then(
      (m) => {
        setSaved(m.text);
        setText(m.text);
        setPath(m.path);
        setConflict(Boolean(m.conflict));
      },
      (e: Error) => setStatus(e),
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
        setConflict(Boolean(m.conflict));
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
          setStatus("Saved and shared with your other devices. Rigsby uses it from the next step.");
          window.setTimeout(() => setStatus(null), 2500);
        },
        (e: Error) => setStatus(new Error(`Not saved: ${e.message} Copy your edits, then press Discard to load the latest.`)),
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
    }, (e: Error) => setStatus(e));
  };

  const count = text.split("\n").filter((l) => /^- \S/.test(l)).length;

  if (conflict) {
    return (
      <div className="memory">
        <ConflictResolver
          onResolved={() => {
            setConflict(false);
            setStatus("Resolved and shared with your other devices.");
            load();
          }}
        />
      </div>
    );
  }

  return (
    <div className="memory">
      <section className="card">
        <div className="card-head">
          <div>
            <h2>Memory</h2>
            <p className="muted">
              Notes Rigsby follows on every run, kept on this laptop and synced with your other devices. Say
              “remember …” to add one by voice, or edit them here. {count} note{count === 1 ? "" : "s"}.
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
            {typeof status === "string" ? ` · ${status}` : dirty ? " · Unsaved changes" : ""}
          </span>
          {status instanceof Error && <StatusText status={status} />}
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
