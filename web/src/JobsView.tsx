import { useCallback, useEffect, useState } from "react";
import { api, type Job, type JobLaptop } from "./api";
import { clockTime, duration, timeAgo } from "./hooks";

const ACTIVE = new Set(["queued", "running"]);
const POLL_MS = 15_000; // also reloads on every change Rigsby hears of (`reloadKey`)

const STATUS: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  interrupted: "Interrupted",
};

/** Claude Code jobs on every laptop of your profile that is online, gathered live (the server stores none). */
export function JobsView({ reloadKey }: { reloadKey: string }) {
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [laptops, setLaptops] = useState<JobLaptop[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(() => {
    api.jobs().then(
      (r) => {
        setJobs(r.jobs);
        setLaptops(r.laptops);
        setError(null);
      },
      (e: Error) => setError(e.message),
    );
  }, []);

  useEffect(load, [load, reloadKey]);
  useEffect(() => {
    const timer = window.setInterval(() => document.visibilityState === "visible" && load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const cancel = (job: Job) => {
    api.cancelJob(job.id).then(load, (e: Error) => setError(e.message));
  };

  const active = (jobs ?? []).filter((j) => ACTIVE.has(j.status));
  const finished = (jobs ?? []).filter((j) => !ACTIVE.has(j.status));

  return (
    <div className="jobs">
      <section className="card">
        <div className="card-head">
          <div>
            <h2>Claude Code jobs</h2>
            <p className="muted">
              Coding work Rigsby handed to your laptops, on every laptop of your profile that is online. Ask for it
              by voice or with <code>rigsby job</code>; the project's folder comes from your memory.
            </p>
          </div>
          <button onClick={load}>Refresh</button>
        </div>
        <div className="laptops">
          {laptops.map((lap) => (
            <span key={lap.key_id} className={`tag ${lap.available ? "tag-ok" : "tag-off"}`} title={lap.reason}>
              <span className="tone-dot" aria-hidden /> {lap.name}
              {lap.available ? (lap.active ? ` · ${lap.active} job${lap.active === 1 ? "" : "s"}` : " · takes jobs") : " · no jobs"}
            </span>
          ))}
          {jobs !== null && laptops.length === 0 && <span className="muted">No laptop is online.</span>}
        </div>
        {laptops.some((l) => !l.available) && (
          <ul className="small-print muted">
            {laptops.filter((l) => !l.available).map((l) => (
              <li key={l.key_id}>{l.name}: {l.reason}</li>
            ))}
          </ul>
        )}
        {error && <p className="error-text">{error}</p>}
      </section>

      {jobs === null && !error && <p className="muted pad">Asking your laptops…</p>}
      {jobs !== null && (
        <>
          <JobList title="Scheduled and running" jobs={active} empty="Nothing scheduled or running."
                   open={open} setOpen={setOpen} cancel={cancel} />
          <JobList title="Finished" jobs={finished} empty="No finished jobs on the laptops online."
                   open={open} setOpen={setOpen} cancel={cancel} />
        </>
      )}
    </div>
  );
}

function JobList(p: {
  title: string;
  jobs: Job[];
  empty: string;
  open: string | null;
  setOpen: (id: string | null) => void;
  cancel: (job: Job) => void;
}) {
  return (
    <section className="card job-list">
      <h3>{p.title}</h3>
      {p.jobs.length === 0 && <p className="muted">{p.empty}</p>}
      {p.jobs.map((job) => (
        <JobItem key={job.id} job={job} open={p.open === job.id}
                 toggle={() => p.setOpen(p.open === job.id ? null : job.id)} cancel={() => p.cancel(job)} />
      ))}
    </section>
  );
}

function when(job: Job): string {
  const now = Date.now() / 1000;
  switch (job.status) {
    case "queued":
      return job.run_at > now ? `at ${clockTime(job.run_at)}` : "next up";
    case "running":
      return `for ${duration(job.started_at, null)}`;
    default:
      return timeAgo(job.finished_at);
  }
}

function JobItem({ job, open, toggle, cancel }: { job: Job; open: boolean; toggle: () => void; cancel: () => void }) {
  return (
    <div className={`job ${open ? "open" : ""}`}>
      <button className="job-head" onClick={toggle} aria-expanded={open}>
        <span className={`status-dot status-${job.status}`} aria-hidden />
        <span className="job-prompt">{job.prompt}</span>
        <span className="job-meta muted">
          {STATUS[job.status] ?? job.status} {when(job)} · {job.laptop_name}
        </span>
      </button>
      {job.status === "running" && job.progress && !open && <p className="job-progress muted">{job.progress}</p>}
      {open && (
        <div className="job-body">
          <dl>
            <dt>Laptop</dt><dd>{job.laptop_name}</dd>
            <dt>Folder</dt><dd><code>{job.folder}</code></dd>
            <dt>From</dt><dd>{job.created_by || "?"}, {clockTime(job.created_at)}</dd>
            {job.run_at > 0 && (<><dt>Runs at</dt><dd>{clockTime(job.run_at)}</dd></>)}
            {job.started_at > 0 && (
              <><dt>Ran</dt><dd>{clockTime(job.started_at)}{job.finished_at ? `, took ${duration(job.started_at, job.finished_at)}` : ""}</dd></>
            )}
            {job.turns > 0 && (<><dt>Cost</dt><dd>{job.turns} turns, ${job.cost_usd.toFixed(2)}</dd></>)}
          </dl>
          <h4>Prompt</h4>
          <pre>{job.prompt}</pre>
          {job.status === "running" && job.progress && (<><h4>Now</h4><p>{job.progress}</p></>)}
          {job.error && (<><h4>Error</h4><p className="error-text">{job.error}</p></>)}
          {job.result && (<><h4>Result</h4><pre>{job.result}</pre></>)}
          {ACTIVE.has(job.status) && (
            <div className="row">
              <button className="danger" onClick={cancel}>Cancel job</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
