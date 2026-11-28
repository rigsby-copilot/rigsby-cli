import { useEffect, useState } from "react";
import { api, type LiveState } from "./api";

/** Live state from /api/events. `null` while connecting; `{live:false}` when Rigsby is unreachable. */
export function useLiveState(): LiveState | null {
  const [state, setState] = useState<LiveState | null>(null);
  useEffect(() => {
    const source = new EventSource("/api/events");
    source.onmessage = (e) => setState(JSON.parse(e.data) as LiveState);
    source.onerror = () => setState({ live: false }); // EventSource reconnects by itself
    return () => source.close();
  }, []);
  return state;
}

/** Tells Rigsby whether this tab is focused, so it hides its overlay while you're here. */
export function usePresence(enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return;
    const focused = () => document.visibilityState === "visible" && document.hasFocus();
    const send = () => api.presence(focused()).catch(() => undefined);
    send();
    const timer = window.setInterval(() => focused() && send(), 2000);
    const events = ["focus", "blur"] as const;
    events.forEach((e) => window.addEventListener(e, send));
    document.addEventListener("visibilitychange", send);
    const leave = () => navigator.sendBeacon?.("/api/presence", new Blob(['{"focused":false}'], { type: "application/json" }));
    window.addEventListener("pagehide", leave);
    return () => {
      window.clearInterval(timer);
      events.forEach((e) => window.removeEventListener(e, send));
      document.removeEventListener("visibilitychange", send);
      window.removeEventListener("pagehide", leave);
      api.presence(false).catch(() => undefined);
    };
  }, [enabled]);
}

/** The route in the URL hash: #/now, #/history/<id>, #/jobs, #/memory. */
export function useRoute(): [string[], (path: string) => void] {
  const parse = () => window.location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const [route, setRoute] = useState(parse);
  useEffect(() => {
    const onChange = () => setRoute(parse());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return [route, (path: string) => (window.location.hash = `#/${path}`)];
}

export function timeAgo(seconds: number | null | undefined): string {
  if (!seconds) return "";
  const diff = Date.now() / 1000 - seconds;
  if (diff < 45) return "just now";
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`;
  return new Date(seconds * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function clockTime(seconds: number | null | undefined): string {
  if (!seconds) return "";
  return new Date(seconds * 1000).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });
}

export function duration(start: number, end: number | null): string {
  const s = Math.max(0, Math.round((end ?? Date.now() / 1000) - start));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}
