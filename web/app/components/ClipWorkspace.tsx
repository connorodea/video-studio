"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { CaptionStyleOption } from "@/lib/captionStyles";
import {
  clipCheckpointUrl, clipProjectId, clipSettingsFromJob, isStudioId, parseClipResults, parseProject,
  retryAfterSeconds, safeClipUrl, validateClipSettings,
  type ClipCheckpoint, type ClipSettings, type StudioProject,
} from "@/lib/clips";
import type { Account, Job } from "@/lib/types";
import { uploadFile } from "@/lib/upload";
import { button, card, input, Notice, PageHeader } from "./ui";

class ClipRequestError extends Error {
  constructor(message: string, readonly status = 0, readonly retryAt = 0) { super(message); }
}

async function request(url: string, signal: AbortSignal, body?: unknown, key?: string): Promise<unknown> {
  const headers = new Headers();
  if (body !== undefined) headers.set("Content-Type", "application/json");
  if (key) headers.set("Idempotency-Key", key);
  const res = await fetch(url, {
    method: body === undefined ? "GET" : "POST", headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.any([signal, AbortSignal.timeout(45_000)]), cache: "no-store",
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = typeof data?.detail === "string" ? data.detail : typeof data?.error === "string" ? data.error : `The server returned ${res.status}.`;
    const hint = res.status === 401 ? " Log in again to resume this attempt."
      : res.status === 404 ? " The project or job is unavailable in this workspace."
      : res.status === 429 ? " Your plan or current queue has reached its limit." : "";
    throw new ClipRequestError(detail + hint, res.status, Date.now() + (retryAfterSeconds(res.headers.get("Retry-After")) ?? 0) * 1000);
  }
  if (!data || typeof data !== "object") throw new ClipRequestError("The server returned an invalid response. Retry to recover this attempt.");
  return data;
}

function parseJob(value: unknown): Job {
  const job = value as Job;
  if (!isStudioId(job?.id) || !["queued", "running", "succeeded", "failed", "cancelled"].includes(job?.status)) {
    throw new ClipRequestError("The server returned an invalid job.");
  }
  if (!["studio_transcribe", "studio_clips"].includes(job.kind ?? String(job.result?.kind))) {
    throw new ClipRequestError("This job is not a clipping or transcription job.");
  }
  return job;
}

function delay(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(new DOMException("Stopped", "AbortError")); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, 2000);
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
  });
}

export function ClipWorkspace({ initial, initialError, account, styles }: {
  initial: ClipCheckpoint;
  initialError: string | null;
  account: Account | null;
  styles: CaptionStyleOption[];
}) {
  const [settings, setSettings] = useState(initial.settings);
  const [saved, setSaved] = useState(initial);
  const [file, setFile] = useState<File | null>(null);
  const [rights, setRights] = useState(false);
  const [project, setProject] = useState<StudioProject | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState("Choose a recording");
  const [uploadPercent, setUploadPercent] = useState(0);
  const [error, setError] = useState<string | null>(initialError);
  const [retryAt, setRetryAt] = useState(0);
  const [now, setNow] = useState(0);
  const [files, setFiles] = useState<Record<string, string>>({});
  const [expiresAt, setExpiresAt] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const checkpoint = useRef(initial);
  const running = useRef<AbortController | null>(null);
  const refreshingRequest = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const mounted = useRef(true);
  const maxSeconds = Math.min(180, account?.limits.max_video_seconds ?? 180);
  const validation = validateClipSettings(settings, maxSeconds);
  const clips = parseClipResults(job?.result);
  const terminalFailure = job?.status === "failed" || job?.status === "cancelled";
  const completedBatch = job?.status === "succeeded" && (job.kind === "studio_clips" || job.result?.kind === "studio_clips");

  const save = useCallback((next: ClipCheckpoint) => {
    checkpoint.current = next;
    setSaved(next);
    window.history.replaceState(null, "", clipCheckpointUrl(next));
  }, []);

  const loadFiles = useCallback(async (id: string, signal: AbortSignal) => {
    const requestedGeneration = generation.current;
    const raw = await request(`/api/jobs/${id}/files`, signal) as { files?: Record<string, unknown>; expires_in?: number };
    const links: Record<string, string> = {};
    if (raw.files && typeof raw.files === "object") {
      for (const [name, value] of Object.entries(raw.files)) {
        const url = safeClipUrl(value, window.location.origin);
        if (url && /^clip-[1-9]\d*\.mp4$/.test(name)) links[name] = `/api/jobs/${id}/clips/${name}`;
      }
    }
    if (signal.aborted || !mounted.current || requestedGeneration !== generation.current) return;
    if (!Object.keys(links).length) throw new ClipRequestError("The clip files are unavailable. They may have expired or been removed.");
    setFiles(links);
    setExpiresAt(Date.now() + Math.max(0, (raw.expires_in ?? 900) - 30) * 1000);
  }, []);

  const execute = useCallback(async (start: ClipCheckpoint, source?: File) => {
    if (running.current) return;
    generation.current += 1;
    refreshingRequest.current?.abort();
    const controller = new AbortController();
    running.current = controller;
    const { signal } = controller;
    setBusy(true); setError(null); setRetryAt(0); setFiles({});
    const current = { ...start, settings: { ...start.settings } };
    const persist = () => { if (!signal.aborted) save({ ...current }); };
    const getProject = async (id: string) => {
      const result = parseProject(await request(`/api/studio/projects/${id}`, signal));
      if (!result) throw new ClipRequestError("The server returned an invalid project.");
      if (!signal.aborted) setProject(result);
      return result;
    };
    const waitForJob = async (value: unknown): Promise<Job> => {
      let active = parseJob(value);
      const projectId = clipProjectId(active);
      if (!projectId || (current.project && current.project !== projectId)) throw new ClipRequestError("This job does not belong to the selected project.");
      current.project = projectId;
      current.job = active.id;
      current.stage = active.kind === "studio_transcribe" ? "transcribe" : "clips";
      if (!current.attempt) {
        const recoveredSettings = clipSettingsFromJob(active);
        if (recoveredSettings) {
          current.settings = recoveredSettings;
          if (!signal.aborted) setSettings(recoveredSettings);
        }
      }
      persist();
      while (!signal.aborted) {
        setJob(active);
        setPhase(current.stage === "transcribe" ? "Transcribing your recording" : "Rendering your clips");
        if (active.status === "failed" || active.status === "cancelled") throw new ClipRequestError(active.error || `This ${current.stage === "transcribe" ? "transcription" : "clip batch"} was ${active.status}.`);
        if (active.status === "succeeded") return active;
        await delay(signal);
        active = parseJob(await request(`/api/jobs/${active.id}`, signal));
      }
      throw new DOMException("Stopped", "AbortError");
    };
    const finish = async (completed: Job) => {
      if (!parseClipResults(completed.result).length) throw new ClipRequestError("No usable clips were returned. Try a recording with clear speech and a shorter minimum clip length.");
      await loadFiles(completed.id, signal);
      if (!signal.aborted) setPhase("Your clips are ready");
    };
    try {
      if (current.job) {
        const recovered = await waitForJob(await request(`/api/jobs/${current.job}`, signal));
        if (current.stage === "clips") { await finish(recovered); return; }
        current.job = undefined;
        current.stage = "clips";
        persist();
      }
      const badSettings = validateClipSettings(current.settings, maxSeconds);
      if (badSettings) throw new ClipRequestError(badSettings);
      if (!current.attempt) { current.attempt = crypto.randomUUID(); persist(); }
      if (!current.project) {
        if (!current.upload) {
          if (!source) throw new ClipRequestError("Choose your recording again to finish uploading.");
          setPhase("Uploading your recording");
          const upload = await uploadFile(source, (sent, total) => { if (!signal.aborted) setUploadPercent(Math.round(sent / total * 100)); }, signal);
          if (signal.aborted) return;
          if (!upload.width || !upload.height) throw new ClipRequestError("Choose a video recording with an audio track, rather than an audio-only file.");
          current.upload = upload.id;
          current.name = source.name.slice(0, 200);
          persist();
        }
        setPhase("Preparing your project");
        const reconcile = async () => {
          const rows = await request(`/api/studio/projects?limit=100&upload_id=${current.upload}`, signal);
          return Array.isArray(rows) ? rows.map(parseProject).find((p) => p?.upload_id === current.upload) ?? null : null;
        };
        let prepared = current.createRequested ? await reconcile() : null;
        if (!prepared && current.createRequested) {
          throw new ClipRequestError("Project creation could not be confirmed. Retry to check for the project without creating a duplicate.");
        }
        if (!prepared) {
          current.createRequested = true;
          persist();
          try {
            prepared = parseProject(await request("/api/studio/projects", signal, { upload_id: current.upload, name: current.name || "Clipping project" }));
          } catch (failure) {
            if (signal.aborted) throw failure;
            // Creation has no idempotency contract. Reconcile an ambiguous response instead of repeating POST.
            if (failure instanceof ClipRequestError && failure.status >= 400 && failure.status < 500) {
              current.createRequested = false; persist(); throw failure;
            }
            prepared = await reconcile();
            if (!prepared) throw new ClipRequestError("Project creation could not be confirmed. Retry to check for the project without creating a duplicate.");
          }
        }
        if (!prepared) throw new ClipRequestError("The server returned an invalid project.");
        current.project = prepared.id;
        current.createRequested = false;
        persist();
      }
      let prepared = await getProject(current.project);
      if (prepared.status !== "ready") {
        current.stage = "transcribe"; persist();
        const queued = await request(`/api/studio/projects/${prepared.id}/transcribe`, signal, {}, `clips-transcribe-${current.attempt}`);
        await waitForJob(queued);
        current.job = undefined; current.stage = "clips"; persist();
        prepared = await getProject(prepared.id);
      }
      if (!prepared.words) throw new ClipRequestError("No speech was found in this recording. Choose a video with clear speech.");
      current.stage = "clips"; persist();
      const queued = await request(`/api/studio/projects/${prepared.id}/clips`, signal, current.settings, `clips-render-${current.attempt}`);
      await finish(await waitForJob(queued));
    } catch (failure) {
      if (!signal.aborted) {
        setError(failure instanceof Error ? failure.message : "The clipping request failed. Retry to recover your attempt.");
        setRetryAt(failure instanceof ClipRequestError ? failure.retryAt : 0);
        setNow(Date.now());
      }
    } finally {
      if (running.current === controller) {
        running.current = null;
        if (mounted.current) setBusy(false);
      }
    }
  }, [loadFiles, maxSeconds, save]);

  useEffect(() => {
    mounted.current = true;
    const timer = setTimeout(() => {
      if (!initialError && (initial.job || initial.attempt)) void execute(initial);
    }, 0);
    return () => { clearTimeout(timer); mounted.current = false; running.current?.abort(); refreshingRequest.current?.abort(); running.current = null; };
  }, [execute, initial, initialError]);

  useEffect(() => {
    if (!retryAt && !expiresAt) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [retryAt, expiresAt]);

  const start = () => {
    if (busy || validation) return;
    const previous = checkpoint.current;
    const newBatch = terminalFailure || completedBatch;
    const next = newBatch
      ? { ...previous, job: undefined, attempt: crypto.randomUUID(), stage: undefined, settings }
      : { ...previous, settings: previous.attempt ? previous.settings : settings };
    if (newBatch) setJob(null);
    save(next);
    void execute(next, file ?? undefined);
  };

  const refresh = async () => {
    if (!job || refreshing || busy) return;
    const controller = new AbortController();
    refreshingRequest.current = controller;
    setRefreshing(true); setError(null);
    try { await loadFiles(job.id, controller.signal); }
    catch (failure) { if (mounted.current && !controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not refresh the downloads."); }
    finally {
      if (refreshingRequest.current === controller) {
        refreshingRequest.current = null;
        if (mounted.current) setRefreshing(false);
      }
    }
  };

  const changeSetting = (value: Partial<ClipSettings>) => setSettings((old) => ({ ...old, ...value }));
  const hasSource = Boolean(file || saved.upload || saved.project);
  const lockedSettings = busy || Boolean(saved.attempt && !terminalFailure && !completedBatch);
  const waiting = retryAt > now;
  const expired = expiresAt > 0 && now >= expiresAt;

  return <div className="space-y-6 pb-12">
    <PageHeader title="Turn recordings into clips" description="Find complete moments, add captions, and export vertical videos ready for review." />
    {initialError ? <Notice title="This clipping link could not be opened">{initialError} <a href="/clips" className="underline">Start a new batch</a>.</Notice> : null}
    <section className={`${card} p-5 sm:p-7`} aria-label="Clip settings">
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="space-y-4">
          <label className="block text-sm font-medium" htmlFor="clip-source">Video recording</label>
          <input id="clip-source" type="file" accept="video/mp4,video/quicktime,video/webm,video/x-matroska,.mkv,.mov,.mp4,.webm" className={input}
            disabled={busy || Boolean(saved.upload || saved.project || initialError)}
            onChange={(event) => { setFile(event.target.files?.[0] ?? null); setError(null); setUploadPercent(0); }} />
          {project ? <p className="text-sm text-muted">Project: {project.name}</p> : null}
          {account ? <p className="text-xs text-muted" data-testid="clip-plan-limits">
            {account.plan} plan: {account.limits.max_upload_seconds ? `up to ${account.limits.max_upload_seconds} seconds per recording; ` : ""}
            {account.limits.max_upload_bytes ? `${Math.floor(account.limits.max_upload_bytes / 1024 / 1024)} MB per upload; ` : ""}
            clips up to {maxSeconds} seconds.
          </p> : <p className="text-xs text-muted">Plan limits could not be loaded. The server checks your upload and clip limits.</p>}
          {!hasSource || file ? <label className="flex items-start gap-2 text-sm text-muted">
            <input type="checkbox" checked={rights} onChange={(event) => setRights(event.target.checked)} disabled={busy} className="mt-1" />
            I own this recording or have permission to edit and publish clips from it.
          </label> : null}
          <p className="text-xs text-muted">Keep this page open through transcription and clip submission. Submitted jobs keep running; reopen this link to resume and retrieve their files.</p>
        </div>
        <fieldset className="grid grid-cols-2 gap-4" disabled={lockedSettings || Boolean(initialError)}>
          <legend className="sr-only">Clip preferences</legend>
          <label className="space-y-1 text-sm">Number of clips<input aria-label="Number of clips" type="number" min={1} max={10} step={1} value={settings.count} onChange={(e) => changeSetting({ count: Number(e.target.value) })} className={input} /></label>
          <label className="space-y-1 text-sm">Caption style<select aria-label="Caption style" value={settings.caption_style ?? "none"} onChange={(e) => changeSetting({ caption_style: e.target.value === "none" ? null : e.target.value })} className={input}>
            {!styles.some((style) => style.id === "pop") ? <option value="pop">Pop</option> : null}
            {styles.map((style) => <option key={style.id} value={style.id}>{style.name}</option>)}
            <option value="none">No captions</option>
          </select></label>
          <label className="space-y-1 text-sm">Minimum seconds<input aria-label="Minimum seconds" type="number" min={5} max={120} step={1} value={settings.min_seconds} onChange={(e) => changeSetting({ min_seconds: Number(e.target.value) })} className={input} /></label>
          <label className="space-y-1 text-sm">Maximum seconds<input aria-label="Maximum seconds" type="number" min={10} max={maxSeconds} step={1} value={settings.max_seconds} onChange={(e) => changeSetting({ max_seconds: Number(e.target.value) })} className={input} /></label>
          <p className="col-span-2 text-xs text-muted">A recording may contain fewer complete moments than requested. Scores rank useful excerpts; they do not predict views.</p>
        </fieldset>
      </div>
      {validation ? <p className="mt-4 text-sm text-danger" role="alert">{validation}</p> : null}
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <button className={button.primary} type="button" onClick={start} disabled={busy || !hasSource || Boolean(file && !rights) || Boolean(validation) || waiting || Boolean(initialError)}>
          {busy ? "Working…" : terminalFailure ? "Retry failed batch" : completedBatch ? "Create another batch" : error && saved.attempt ? "Resume attempt" : "Create clips"}
        </button>
        {(saved.upload || saved.project || initialError) && !busy ? <a href="/clips" className={button.secondary}>New recording</a> : null}
        {waiting ? <span className="text-sm text-muted">Retry in {Math.max(1, Math.ceil((retryAt - now) / 1000))} seconds.</span> : null}
      </div>
    </section>
    {error && error !== initialError ? <Notice title="Clipping needs attention">{error}</Notice> : null}
    {(busy || job) ? <section className={`${card} space-y-3 p-5`} aria-label="Clipping progress" aria-live="polite">
      <h2 className="font-semibold">{phase}</h2>
      {phase.startsWith("Uploading") ? <progress aria-label="Upload progress" max={100} value={uploadPercent} className="w-full" /> : null}
      {job && busy ? <><p className="text-sm text-muted">{job.detail || (job.status === "queued" ? "Waiting for a worker" : job.stage || "Processing")}</p><progress aria-label="Job progress" max={1} value={Math.min(1, Math.max(0, job.progress))} className="w-full" /></> : null}
      {job?.status === "succeeded" && clips.length ? <p className="text-sm text-muted">{clips.length} {clips.length === 1 ? "clip" : "clips"} ready. Review the framing and captions before publishing.</p> : null}
    </section> : null}
    {clips.length ? <section className="space-y-4" aria-label="Your clips">
      <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-xl font-semibold">Your clips</h2><button type="button" className={button.secondary} onClick={() => void refresh()} disabled={refreshing || busy}>{refreshing ? "Refreshing…" : "Refresh downloads"}</button></div>
      {expired ? <Notice tone="warn" title="Download links have expired">Refresh downloads to play or save your clips.</Notice> : null}
      <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">{clips.map((clip) => <article key={clip.file} className={`${card} overflow-hidden`}>
        {files[clip.file] && !expired ? <video className="aspect-[9/16] max-h-[34rem] w-full bg-black" controls playsInline preload="metadata" src={files[clip.file]} aria-label={`Preview ${clip.file}`} onError={() => setError("A preview could not be played. Refresh downloads, then try again.")} /> : <div className="grid aspect-[9/16] max-h-[34rem] place-items-center bg-sunken p-5 text-center text-sm text-muted">Refresh downloads to load this clip.</div>}
        <div className="space-y-3 p-4"><div className="flex justify-between gap-2"><h3 className="font-semibold">{clip.file}</h3><span className="text-sm text-muted">{(clip.duration_ms / 1000).toFixed(1)}s</span></div>
          <p className="text-xs text-muted">Selection score {clip.score.toFixed(2)} · Source {(clip.start_ms / 1000).toFixed(1)}–{(clip.end_ms / 1000).toFixed(1)}s</p>
          {clip.text ? <p className="text-sm">{clip.text}</p> : null}
          {clip.reasons.length ? <ul className="list-inside list-disc text-xs text-muted">{clip.reasons.map((reason, index) => <li key={`${index}-${reason}`}>{reason}</li>)}</ul> : null}
          {files[clip.file] && !expired ? <a href={`${files[clip.file]}?download=1`} download={clip.file} className={button.secondary}>Download {clip.file}</a> : null}
        </div>
      </article>)}</div>
    </section> : null}
  </div>;
}
