// Types and calls for the API served by `rigsby start` (client/rigsby_client/portal/server.py).

export type Tone = "info" | "busy" | "ok" | "warn" | "error" | "listen";
export type Phase = "idle" | "listening" | "transcribing" | "running";

export interface PanelButton {
  id: string;
  label: string;
  primary: boolean;
}

export interface Panel {
  title: string;
  body: string;
  tone: Tone;
  buttons: PanelButton[];
}

export interface Action {
  type: string;
  [field: string]: unknown;
}

export interface Step {
  index: number;
  screen_summary: string;
  progress: string;
  action: Action;
  sensitive: boolean;
  result: { ok: boolean; message: string } | null;
  foreground_package: string | null;
  started_at: number;
}

export interface LiveRun {
  id: string | null;
  objective: string;
  source: string;
  selected_text: string | null;
  status: string;
  summary: string | null;
  steps: Step[];
  notes: string[];
  started_at: number;
  finished_at: number | null;
}

export interface LiveState {
  live: boolean;
  /** Bumped whenever a Claude Code job changes on any laptop. */
  jobs_version?: number;
  phase?: Phase;
  panel?: Panel | null;
  run?: LiveRun | null;
  waiting?: { kind: "question" | "approval"; text: string } | null;
  portal_focused?: boolean;
}

export interface RunSummary {
  id: string;
  objective: string;
  status: string;
  summary: string | null;
  source: string;
  selected_text: string | null;
  started_at: number;
  finished_at: number | null;
  step_count: number;
}

export interface RunDetail {
  id: string;
  objective: string;
  status: string;
  summary: string | null;
  source?: string;
  selected_text?: string | null;
  memory?: string;
  notes: string[];
  steps: Step[];
  started_at: number;
  finished_at: number | null;
  screenshots: string[];
}

export interface Memory {
  text: string;
  path: string;
  /** A sync found the same notes changed differently on two devices; see `memoryConflict`. */
  conflict?: boolean;
}

export interface MemoryConflict {
  ours: string;
  theirs: string;
  base: string;
  /** Both versions with git conflict markers: the starting point for the resolution. */
  merged: string;
}

/** A Claude Code job, held and run by one of your laptops (rigsby_core/models/job.py). */
export interface Job {
  id: string;
  prompt: string;
  folder: string;
  run_at: number;
  created_at: number;
  created_by: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled" | "interrupted";
  laptop: string;
  laptop_name: string;
  started_at: number;
  finished_at: number;
  progress: string;
  result: string;
  error: string;
  cost_usd: number;
  turns: number;
  /** "direct": a Claude Code session you started yourself (claude_sessions.py). Absent: started by Rigsby. */
  origin?: string;
  title?: string;
  prompts?: number;
  last_prompt?: string;
  /** "every day 19:00"; "" or absent: it runs once. */
  repeat?: string;
  /** It's given the jobs that ended in the last so many hours. */
  past_hours?: number;
}

export interface JobLaptop {
  key_id: string;
  name: string;
  available: boolean;
  reason: string;
  active: number;
}

export interface RoomMember {
  email: string;
  name: string;
  responsibilities: string;
  joined_at: number;
  left_at?: number;
}

export interface RoomMessage {
  id: string;
  from: string;
  name: string;
  /** Who it's for (emails); empty means everyone. Every member can read every message. */
  to: string[];
  text: string;
  at: number;
  via: string;
  kind: "message" | "request" | "reply";
  status?: string;
  re?: string;
}

export interface RoomRequest extends RoomMessage {
  room: string;
  status: string;
  reply: string;
  replied_at: number;
}

export interface Room {
  room: string;
  active: boolean;
  owner: string;
  you_own: boolean;
  you: string;
  created_at: number;
  expires_at: number;
  joined_at: number;
  left_at: number;
  members: RoomMember[];
  collaboration: string;
  messages: RoomMessage[];
  conflict: boolean;
  /** Set when another, older room has the same ID and passkey: the two never merge. */
  duplicate_of: { owner: string; created_at: number } | null;
  /** For a room you left: the read-only backup this was read from ("" for a current room). */
  snapshot: string;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { error?: string }).error ?? `${res.status} ${res.statusText}`);
  return data as T;
}

export const api = {
  runs: () => request<RunSummary[]>("GET", "/api/runs"),
  run: (id: string) => request<RunDetail>("GET", `/api/runs/${id}`),
  screenshotUrl: (id: string, name: string) => `/api/runs/${id}/${name}`,
  memory: () => request<Memory>("GET", "/api/memory"),
  /** `base` is the text the edit started from; the server refuses (409) if the file has changed since. */
  saveMemory: (text: string, base: string) => request<Memory>("PUT", "/api/memory", { text, base }),
  memoryConflict: () => request<MemoryConflict>("GET", "/api/memory/conflict"),
  /** Saved as a merge commit with both devices' histories as parents. */
  resolveMemory: (text: string) => request<Memory>("POST", "/api/memory/resolve", { text }),
  jobs: () => request<{ jobs: Job[]; laptops: JobLaptop[] }>("GET", "/api/jobs"),
  rooms: () => request<{ current: Room[]; previous: Room[] }>("GET", "/api/rooms"),
  createRoom: (room: string, passkey: string, hours: number, responsibilities: string) =>
    request<Room>("POST", "/api/rooms", { action: "create", room, passkey, hours, responsibilities }),
  joinRoom: (room: string, passkey: string, responsibilities: string) =>
    request<Room>("POST", "/api/rooms", { action: "join", room, passkey, responsibilities }),
  leaveRoom: (room: string) => request<unknown>("POST", `/api/rooms/${room}/leave`, {}),
  /** `base` is the text the edit started from: refused (409) if collaboration.md changed since. */
  saveCollaboration: (room: string, text: string, base: string) =>
    request<Room>("PUT", `/api/rooms/${room}/collaboration`, { text, base }),
  setResponsibilities: (room: string, responsibilities: string) =>
    request<Room>("PUT", `/api/rooms/${room}/me`, { responsibilities }),
  sendMessage: (room: string, text: string, to: string[], kind: "message" | "request" = "message") =>
    request<RoomMessage>("POST", `/api/rooms/${room}/messages`, { text, to, kind }),
  roomRequests: () => request<{ incoming: RoomRequest[]; outgoing: RoomRequest[] }>("GET", "/api/rooms/requests"),
  replyRequest: (id: string, status: string, text = "") =>
    request<RoomRequest>("POST", `/api/rooms/requests/${id}/reply`, { status, text }),
  roomConflict: (room: string) => request<MemoryConflict>("GET", `/api/rooms/${room}/conflict`),
  resolveRoom: (room: string, text: string) => request<Room>("POST", `/api/rooms/${room}/resolve`, { text }),
  cancelJob: (id: string) => request<Job>("POST", `/api/jobs/${id}/cancel`, {}),
  start: (objective: string) => request<{ ok: true }>("POST", "/api/run", { objective }),
  answer: (text: string) => request<{ ok: true }>("POST", "/api/answer", { text }),
  stop: () => request<{ ok: true }>("POST", "/api/stop", {}),
  press: (id: string) => request<{ ok: true }>("POST", `/api/buttons/${id}`, {}),
  presence: (focused: boolean) => request<{ ok: true }>("POST", "/api/presence", { focused }),
};

/** Same wording as Action.describe() in core/rigsby_core/models/action.py. */
export function describeAction(a: Action): string {
  const s = (k: string) => String(a[k] ?? "");
  switch (a.type) {
    case "tap":
    case "long_press":
      return `${a.type === "tap" ? "Tap" : "Long-press"} at (${s("x")}, ${s("y")})`;
    case "tap_element":
      return `Tap element [${s("element")}]`;
    case "swipe":
      return `Swipe (${s("x")}, ${s("y")}) → (${s("x2")}, ${s("y2")})`;
    case "scroll":
      return `Scroll ${s("direction")}`;
    case "type_text":
      return `Type “${s("text")}”${a.submit ? " and submit" : ""}`;
    case "launch_app":
      return `Open ${s("app")}`;
    case "find_app":
      return a.query ? `Look for app “${s("query")}”` : "List apps";
    case "wait":
      return `Wait ${a.seconds ?? 1.5}s`;
    case "back":
      return "Back";
    case "home":
      return "Home";
    case "ask_user":
      return `Asked: ${s("question")}`;
    case "wait_for_user":
      return `Waited for you: ${s("reason")}`;
    case "remember":
      return `Noted: ${s("note")}`;
    case "room_message":
      return `Message in ${s("room")} to ${s("to") || "everyone"}: “${s("text")}”`;
    case "room_request":
      return `Ask ${s("to")}'s Rigsby in ${s("room")}: “${s("text")}”`;
    case "done":
      return `Done: ${s("summary")}`;
    case "fail":
      return `Gave up: ${s("summary")}`;
    default:
      return a.type;
  }
}
