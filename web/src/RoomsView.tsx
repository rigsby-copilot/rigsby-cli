import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type Room, type RoomMessage } from "./api";
import { timeAgo } from "./hooks";
import { ConflictResolver } from "./MemoryView";
import { ErrorText, StatusText, type Status } from "./errors";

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
  const [status, setStatus] = useState<Status>(null);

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
    call.then(done, (err: Error) => setStatus(err));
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
          <StatusText status={status} />
        </div>
      </form>
    </section>
  );
}

/** The room's messages, newest last, and a box to send one (to everyone or one member). */
function Messages({ room, onSent }: { room: Room; onSent: () => void }) {
  const [text, setText] = useState("");
  const [to, setTo] = useState("");
  const [asking, setAsking] = useState(false);
  const [status, setStatus] = useState<Status>(null);
  const others = room.members.filter((m) => !m.left_at && m.email !== room.you);
  const nameOf = (email: string) =>
    email === room.you ? "you" : room.members.find((m) => m.email === email)?.name || email;
  // A request's status: the latest reply from the member it was for.
  const replies = new Map<string, RoomMessage>();
  for (const m of room.messages) if (m.kind === "reply" && m.re) replies.set(m.re, m);
  const decline = (id: string) =>
    api.replyRequest(id, "declined", window.prompt("Why? (optional)") ?? "").then(onSent, (e: Error) =>
      setStatus(e),
    );
  const line = (m: RoomMessage) => {
    const reply = m.kind === "request" ? replies.get(m.id) : undefined;
    const forMe = m.kind === "request" && m.to.includes(room.you);
    return (
      <li key={m.id} className={`${m.from === room.you ? "mine" : ""} ${m.kind}`}>
        <div className="muted">
          <strong>{m.from === room.you ? "You" : m.name}</strong>
          {m.via === "rigsby" ? " (via Rigsby)" : ""}
          {m.kind === "request"
            ? ` asks ${m.to.map(nameOf).join(", ")}'s Rigsby`
            : m.kind === "reply"
              ? ` → ${m.to.map(nameOf).join(", ")}: ${m.status}`
              : ` → ${m.to.length ? m.to.map(nameOf).join(", ") : "everyone"}`}{" "}
          · {timeAgo(m.at)}
        </div>
        <div className="message-text">{m.text}</div>
        {m.kind === "request" && (
          <div className="muted">
            Request {m.id.slice(0, 8)}: {reply ? reply.status : "waiting for an answer"}
            {forMe && !reply && room.active && (
              <>
                {" "}· Accept it in a terminal, where Rigsby asks you before each sensitive step:{" "}
                <code>rigsby room accept {m.id.slice(0, 8)}</code>{" "}
                <button type="button" onClick={() => decline(m.id)}>
                  Decline
                </button>
              </>
            )}
          </div>
        )}
      </li>
    );
  };
  const send = (e: FormEvent) => {
    e.preventDefault();
    setStatus("Sending…");
    api.sendMessage(room.room, text, to ? [to] : [], asking ? "request" : "message").then(
      () => {
        setText("");
        setAsking(false);
        setStatus(null);
        onSent();
      },
      (err: Error) => setStatus(new Error(`Not sent: ${err.message}`)),
    );
  };
  return (
    <>
      <h3>Messages</h3>
      <p className="muted">
        Every member can read every message; “to” says who it's for and who is notified. Every member's Rigsby sees
        the latest ones.
      </p>
      {room.messages.length === 0 ? (
        <p className="muted">No messages yet.</p>
      ) : (
        <ul className="messages">{room.messages.map(line)}</ul>
      )}
      {room.active && (
        <form className="row add-note" onSubmit={send}>
          <select aria-label="To" value={to} onChange={(e) => { setTo(e.target.value); if (!e.target.value) setAsking(false); }}>
            <option value="">Everyone</option>
            {others.map((m) => (
              <option key={m.email} value={m.email}>
                {m.name || m.email}
              </option>
            ))}
          </select>
          <label className="muted" title="Ask their Rigsby to do this; it runs only if they accept">
            <input type="checkbox" checked={asking} disabled={!to} onChange={(e) => setAsking(e.target.checked)} /> Ask
            their Rigsby
          </label>
          <input
            aria-label="Message"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={asking ? "What should their Rigsby do?" : "Message the room"}
            maxLength={2000}
          />
          <button className="primary" type="submit" disabled={!text.trim() || (asking && !to)}>
            {asking ? "Ask" : "Send"}
          </button>
        </form>
      )}
      <StatusText status={status} />
    </>
  );
}

/** One room: its members and their responsibilities, yours to edit, and the shared collaboration.md. */
function RoomDetail({ room, onChanged, onLeft }: { room: Room; onChanged: () => void; onLeft: () => void }) {
  const [saved, setSaved] = useState(room.collaboration);
  const [text, setText] = useState(room.collaboration);
  const me = room.members.find((m) => m.email === room.you);
  const [mine, setMine] = useState(me?.responsibilities ?? "");
  const [status, setStatus] = useState<Status>(null);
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
      (e: Error) => setStatus(new Error(`Not saved: ${e.message}`)),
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
              api.leaveRoom(room.room).then(onLeft, (e: Error) => setStatus(e))
            }
          >
            Leave
          </button>
        )}
      </div>

      {room.duplicate_of && (
        <p className="error-text">
          Another room with this ID and passkey already existed (created by {room.duplicate_of.owner}). The two are
          never merged: leave this one and create a room with a new ID.
        </p>
      )}
      {room.snapshot && (
        <p className="muted">
          A read-only backup from when you left, not the live room. Joining again starts a fresh copy from the
          members. Saved at {room.snapshot}
        </p>
      )}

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
            api.setResponsibilities(room.room, mine).then(onChanged, (err: Error) => setStatus(err));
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

      <Messages room={room} onSent={onChanged} />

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
        <span className="muted">{(status instanceof Error ? <StatusText status={status} /> : status) ?? (dirty ? "Unsaved changes" : "")}</span>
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
        {error && <ErrorText text={error} />}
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
