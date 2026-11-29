import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type Room } from "./api";
import { timeAgo } from "./hooks";
import { ConflictResolver } from "./MemoryView";

const POLL_MS = 5_000;

function ends(room: Room): string {
  if (!room.expires_at) return "Permanent";
  const at = new Date(room.expires_at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  return room.expires_at * 1000 > Date.now() ? `Temporary, ends ${at}` : `Ended ${at}`;
}

/** Create or join a room: its ID and passkey (and, for a new room, how long it lasts). */
function NewRoom({ onDone }: { onDone: (room: string) => void }) {
  const [mode, setMode] = useState<"join" | "create">("join");
  const [room, setRoom] = useState("");
  const [passkey, setPasskey] = useState("");
  const [hours, setHours] = useState("");
  const [responsibilities, setResponsibilities] = useState("");
  const [status, setStatus] = useState<string | null>(null);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setStatus(mode === "join" ? "Checking the room with its members…" : "Creating…");
    const id = room.trim().toLowerCase();
    const done = (r: Room) => {
      setStatus(null);
      setRoom("");
      setPasskey("");
      setHours("");
      setResponsibilities("");
      onDone(r.room);
    };
    const call =
      mode === "join"
        ? api.joinRoom(id, passkey, responsibilities)
        : api.createRoom(id, passkey, Number(hours) || 0, responsibilities);
    call.then(done, (err: Error) => setStatus(err.message));
  };

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>{mode === "join" ? "Join a room" : "Create a room"}</h2>
          <p className="muted">
            {mode === "join"
              ? "Ask the room's owner for its ID and passkey. Someone in the room must be online to let you in."
              : "Pick an ID and a passkey, then share both with the people you want in the room. Nobody can delete a room; anyone can leave."}
          </p>
        </div>
        <div className="row">
          <button className={mode === "join" ? "primary" : ""} onClick={() => setMode("join")} type="button">
            Join
          </button>
          <button className={mode === "create" ? "primary" : ""} onClick={() => setMode("create")} type="button">
            Create
          </button>
        </div>
      </div>
      <form className="room-form" onSubmit={submit}>
        <label>
          Room ID
          <input value={room} onChange={(e) => setRoom(e.target.value)} placeholder="launch-team" required />
        </label>
        <label>
          Passkey
          <input type="password" value={passkey} onChange={(e) => setPasskey(e.target.value)} minLength={8} required />
        </label>
        {mode === "create" && (
          <label>
            Lasts (hours; empty for a permanent room)
            <input type="number" min="0" step="any" value={hours} onChange={(e) => setHours(e.target.value)} />
          </label>
        )}
        <label>
          Your responsibilities in the room
          <input
            value={responsibilities}
            onChange={(e) => setResponsibilities(e.target.value)}
            placeholder="e.g. Backend and the API"
          />
        </label>
        <div className="row">
          <button className="primary" type="submit" disabled={!room.trim() || passkey.length < 8}>
            {mode === "join" ? "Join" : "Create"}
          </button>
          {status && <span className="muted">{status}</span>}
        </div>
      </form>
    </section>
  );
}

/** One room: its members and their responsibilities, yours to edit, and the shared collaboration.md. */
function RoomDetail({ room, onChanged, onLeft }: { room: Room; onChanged: () => void; onLeft: () => void }) {
  const [saved, setSaved] = useState(room.collaboration);
  const [text, setText] = useState(room.collaboration);
  const me = room.members.find((m) => m.email === room.you);
  const [mine, setMine] = useState(me?.responsibilities ?? "");
  const [status, setStatus] = useState<string | null>(null);
  const dirty = text !== saved;

  // Follow changes from the other members while not editing.
  useEffect(() => {
    if (!dirty) {
      setSaved(room.collaboration);
      setText(room.collaboration);
    }
  }, [room.collaboration, dirty]);

  if (room.conflict) {
    return (
      <ConflictResolver
        title={`${room.room}: collaboration.md conflict`}
        description="Two members changed the same part of collaboration.md differently. Nothing has been lost: both versions are below. Edit the text to keep, then save; it goes to every member."
        load={() => api.roomConflict(room.room)}
        resolve={(t) => api.resolveRoom(room.room, t)}
        onResolved={onChanged}
      />
    );
  }

  const save = () => {
    setStatus("Saving…");
    api.saveCollaboration(room.room, text, saved).then(
      (r) => {
        setSaved(r.collaboration);
        setText(r.collaboration);
        setStatus("Saved and shared with the room.");
        onChanged();
      },
      (e: Error) => setStatus(`Not saved: ${e.message}`),
    );
  };

  const people = room.members.filter((m) => !m.left_at);
  const gone = room.members.filter((m) => m.left_at);

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>{room.room}</h2>
          <p className="muted">
            {ends(room)} · owner {room.you_own ? "you" : room.owner || "?"}
            {room.left_at ? ` · you left ${timeAgo(room.left_at)}` : ""}
          </p>
        </div>
        {room.active && (
          <button
            onClick={() =>
              window.confirm(`Leave ${room.room}? You can join again with its ID and passkey.`) &&
              api.leaveRoom(room.room).then(onLeft, (e: Error) => setStatus(e.message))
            }
          >
            Leave
          </button>
        )}
      </div>

      <h3>Members</h3>
      <ul className="members">
        {people.map((m) => (
          <li key={m.email}>
            <strong>{m.email === room.you ? "You" : m.name || m.email}</strong>
            <span className="muted"> {m.email}</span>
            <div>{m.responsibilities || <span className="muted">No responsibilities given</span>}</div>
          </li>
        ))}
        {gone.map((m) => (
          <li key={m.email} className="muted">
            {m.name || m.email} left {timeAgo(m.left_at)}
          </li>
        ))}
      </ul>

      {room.active && (
        <form
          className="row add-note"
          onSubmit={(e) => {
            e.preventDefault();
            api.setResponsibilities(room.room, mine).then(onChanged, (err: Error) => setStatus(err.message));
          }}
        >
          <input
            aria-label="Your responsibilities"
            value={mine}
            onChange={(e) => setMine(e.target.value)}
            placeholder="Your responsibilities in this room"
          />
          <button type="submit" disabled={mine === (me?.responsibilities ?? "")}>
            Save
          </button>
        </form>
      )}

      <h3>collaboration.md</h3>
      <p className="muted">
        Shared with every member and their devices, and read by every member's Rigsby. Clean edits merge by
        themselves; if two people change the same lines, you'll be asked which to keep.
      </p>
      <textarea
        aria-label="collaboration.md"
        className="memory-text"
        value={text}
        onChange={(e) => setText(e.target.value)}
        readOnly={!room.active}
      />
      <div className="memory-foot">
        <span className="muted">{status ?? (dirty ? "Unsaved changes" : "")}</span>
        {room.active && (
          <div className="row">
            <button disabled={!dirty} onClick={() => setText(saved)}>
              Discard
            </button>
            <button className="primary" disabled={!dirty} onClick={save}>
              Save
            </button>
          </div>
        )}
      </div>
    </section>
  );
}

/** Rooms: work with other people's Rigsbys. Kept on your devices; the server only checks who shares a room. */
export function RoomsView({ selected, onSelect }: { selected: string | null; onSelect: (id: string | null) => void }) {
  const [rooms, setRooms] = useState<{ current: Room[]; previous: Room[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api.rooms().then(
      (r) => {
        setRooms(r);
        setError(null);
      },
      (e: Error) => setError(e.message),
    );
  }, []);
  useEffect(load, [load]);
  useEffect(() => {
    const timer = window.setInterval(() => document.visibilityState === "visible" && load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const all = [...(rooms?.current ?? []), ...(rooms?.previous ?? [])];
  const open = all.find((r) => r.room === selected) ?? null;

  return (
    <div className="rooms">
      <aside className="card room-list">
        <h2>Rooms</h2>
        {error && <p className="error-text">{error}</p>}
        <h3>Current</h3>
        {rooms && rooms.current.length === 0 && <p className="muted">Not in any room yet.</p>}
        {rooms?.current.map((r) => (
          <button key={r.room} className={`room-item ${selected === r.room ? "active" : ""}`} onClick={() => onSelect(r.room)}>
            <strong>{r.room}</strong>
            <span className="muted">
              {r.members.filter((m) => !m.left_at).length} members{r.expires_at ? " · temporary" : ""}
              {r.conflict ? " · needs you" : ""}
            </span>
          </button>
        ))}
        {rooms && rooms.previous.length > 0 && <h3>Previously connected</h3>}
        {rooms?.previous.map((r) => (
          <button key={r.room} className={`room-item muted ${selected === r.room ? "active" : ""}`} onClick={() => onSelect(r.room)}>
            <strong>{r.room}</strong>
            <span>{r.left_at ? `left ${timeAgo(r.left_at)}` : "ended"}</span>
          </button>
        ))}
        <button className="room-item" onClick={() => onSelect(null)}>
          + Create or join a room
        </button>
      </aside>
      <div className="room-main">
        {open ? (
          <RoomDetail key={open.room} room={open} onChanged={load} onLeft={() => { load(); }} />
        ) : (
          <NewRoom onDone={(id) => { load(); onSelect(id); }} />
        )}
      </div>
    </div>
  );
}
