"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CaptionStyleOption } from "@/lib/captionStyles";
import {
  clipCheckpointUrl, clipProjectId, clipSettingsFromJob, isStudioId, parseClipResults, parseProject,
  recoverLegacyClipProject, retryAfterSeconds, safeClipUrl, validateClipSettings,
  clipWorkflowActive, followClipWorkflow, parseClipWorkflow, parseClipWorkflowList,
  type ClipCheckpoint, type ClipSettings, type StudioProject, type ClipWorkflow,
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
  const [workflow, setWorkflow] = useState<ClipWorkflow | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [cancelSubmitted, setCancelSubmitted] = useState(false);
  const [recent, setRecent] = useState<ClipWorkflow[]>([]);
  const [recentLoading, setRecentLoading] = useState(false);
  const [recentMore, setRecentMore] = useState(false);
  const [recentError, setRecentError] = useState<string | null>(null);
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
  const cancellationRequest = useRef<AbortController | null>(null);
  const recentRequest = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const mounted = useRef(true);
  const maxSeconds = Math.min(180, account?.limits.max_video_seconds ?? 180);
  const terminalFailure = workflow ? workflow.state === "failed" || workflow.state === "cancelled" : job?.status === "failed" || job?.status === "cancelled";
  const succeededClipJob = job?.status === "succeeded" && (job.kind === "studio_clips" || job.result?.kind === "studio_clips");
  const completedBatch = workflow ? workflow.state === "succeeded" && succeededClipJob && job?.id === workflow.clips_job_id : succeededClipJob;
  const resuming = Boolean((saved.attempt || saved.workflow || saved.job) && !terminalFailure && !completedBatch);
  const validation = resuming ? null : validateClipSettings(settings, maxSeconds);
  const clips = workflow && workflow.state !== "succeeded" ? [] : parseClipResults(job?.result);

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
    setBusy(true); setError(null); setRetryAt(0); setFiles({}); setJob(null);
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
    const waitForWorkflow = async (first: unknown) => {
      let recorded = false;
      const completed = await followClipWorkflow(first, { id: current.workflow, projectId: current.project }, {
        signal,
        readWorkflow: (id) => request(`/api/studio/clip-workflows/${id}`, signal),
        readJob: async (id) => parseJob(await request(`/api/jobs/${id}`, signal)),
        wait: () => delay(signal),
        onWorkflow: (row) => {
          if (!recorded) {
            // Save the server receipt before reading the first native job. Reload or
            // another device needs only the workflow ID, not the browser's old options.
            current.workflow = row.id;
            current.project = row.project_id;
            current.durable = true;
            current.settings = row.settings;
            delete current.job;
            delete current.stage;
            delete current.createKey;
            delete current.createRequested;
            persist();
            setSettings(row.settings);
            recorded = true;
          }
          setWorkflow(row);
          setPhase(row.cancel_pending ? "Cancelling your batch" : ({
            transcribing: "Transcribing your recording", waiting: "Waiting for clip capacity",
            clipping: "Rendering your clips", succeeded: "Loading your clips",
            failed: "Clipping failed", cancelled: "Clipping cancelled",
          })[row.state]);
        },
        onJob: setJob,
      });
      await finish(completed);
    };
    try {
      if (current.workflow) {
        await waitForWorkflow(await request(`/api/studio/clip-workflows/${current.workflow}`, signal));
        return;
      }
      if (current.job) {
        const recovered = await waitForJob(await request(`/api/jobs/${current.job}`, signal));
        if (current.stage === "clips") { await finish(recovered); return; }
        current.job = undefined;
        current.stage = "clips";
        persist();
      }
      // The server checks current entitlements after idempotency replay. A downgraded
      // plan must not prevent recovering a previously accepted durable request.
      const badSettings = validateClipSettings(current.settings, current.durable ? 180 : maxSeconds);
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
        const upload = current.upload;
        const name = current.name?.trim() || "Clipping project";
        let prepared: StudioProject | null;
        if (current.createRequested) {
          // Old links predate durable server receipts. Never issue a second uncorrelated POST.
          const rows = await request(`/api/studio/projects?limit=100&upload_id=${upload}`, signal);
          prepared = recoverLegacyClipProject(rows, upload, name);
          if (!prepared) throw new ClipRequestError("This older project creation could not be confirmed. Retry to check for it, or start a new recording. No duplicate project was created.");
        } else {
          // Persist both the canonical name and independent creation UUID before issuing POST.
          // If the request or its response is lost, resume sends the identical key and body.
          current.name = name;
          current.createKey ??= crypto.randomUUID();
          persist();
          prepared = parseProject(await request("/api/studio/projects", signal, { upload_id: upload, name }, `clips-create-${current.createKey}`));
        }
        if (!prepared || prepared.upload_id !== upload) throw new ClipRequestError("The server returned a project that does not match this recording.");
        current.project = prepared.id;
        if (!signal.aborted) setProject(prepared);
        delete current.createKey;
        delete current.createRequested;
        persist();
      }
      if (current.durable) {
        const accepted = await request(`/api/studio/projects/${current.project}/clip-workflows`, signal, current.settings, `clips-workflow-${current.attempt}`);
        await waitForWorkflow(accepted);
        return;
      }
      // Unmarked historical checkpoints must finish using their original native keys.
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
      if (!initialError && (initial.job || initial.attempt || initial.workflow)) void execute(initial);
    }, 0);
    return () => { clearTimeout(timer); mounted.current = false; running.current?.abort(); refreshingRequest.current?.abort(); cancellationRequest.current?.abort(); running.current = null; };
  }, [execute, initial, initialError]);

  useEffect(() => {
    if (!retryAt && !expiresAt) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [retryAt, expiresAt]);

  const loadRecent = useCallback(async (before?: string) => {
    if (recentRequest.current) return;
    const controller = new AbortController();
    recentRequest.current = controller;
    setRecentLoading(true); setRecentError(null);
    try {
      const rows = parseClipWorkflowList(await request(`/api/studio/clip-workflows?limit=20${before ? `&before=${before}` : ""}`, controller.signal));
      if (!rows) throw new ClipRequestError("The server returned an invalid clipping history.");
      if (controller.signal.aborted) return;
      setRecent((previous) => before ? [...previous, ...rows.filter((row) => !previous.some((old) => old.id === row.id))] : rows);
      setRecentMore(rows.length === 20);
    } catch (failure) {
      if (!controller.signal.aborted) setRecentError(failure instanceof Error ? failure.message : "Could not load clipping history.");
    } finally {
      if (recentRequest.current === controller) {
        recentRequest.current = null;
        setRecentLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!initialError && !initial.job && !initial.attempt && !initial.workflow) {
      const timer = setTimeout(() => void loadRecent(), 0);
      return () => {
        clearTimeout(timer);
        const active = recentRequest.current;
        recentRequest.current = null;
        active?.abort();
      };
    }
  }, [initial, initialError, loadRecent]);

  const start = () => {
    if (busy || cancelling || validation) return;
    const previous = checkpoint.current;
    const newBatch = terminalFailure || completedBatch;
    const existingAttempt = Boolean(previous.attempt || previous.workflow || previous.job || previous.stage || previous.createRequested || previous.createKey);
    const next: ClipCheckpoint = newBatch
      ? { project: previous.project, upload: previous.upload, name: previous.name, attempt: crypto.randomUUID(), durable: true, settings }
      : { ...previous, durable: existingAttempt ? previous.durable : true,
        settings: existingAttempt ? previous.settings : settings };
    if (newBatch) { setJob(null); setWorkflow(null); setCancelSubmitted(false); }
    save(next);
    void execute(next, file ?? undefined);
  };

  const cancelWorkflow = async () => {
    if (!workflow || !clipWorkflowActive(workflow) || workflow.cancel_pending || cancelling || cancelSubmitted || cancellationRequest.current) return;
    const controller = new AbortController();
    const requestedGeneration = generation.current;
    cancellationRequest.current = controller;
    setCancelling(true);
    try {
      const result = parseClipWorkflow(await request(`/api/studio/clip-workflows/${workflow.id}/cancel`, controller.signal, {}));
      if (!result || result.id !== workflow.id || result.project_id !== workflow.project_id) throw new ClipRequestError("The cancellation response does not match this workflow.");
      if (controller.signal.aborted || requestedGeneration !== generation.current || !mounted.current) return;
      setCancelSubmitted(true);
      // The ongoing status poll remains authoritative, including a concurrent
      // successful completion. If polling had stopped, resume it from the receipt.
      if (!running.current) void execute(checkpoint.current);
    } catch (failure) {
      if (!controller.signal.aborted && requestedGeneration === generation.current && mounted.current) {
        setError(failure instanceof Error ? failure.message : "Could not cancel this workflow.");
      }
    } finally {
      if (cancellationRequest.current === controller) {
        cancellationRequest.current = null;
        if (mounted.current) setCancelling(false);
      }
    }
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
  const hasSource = Boolean(file || saved.upload || saved.project || saved.workflow);
  const lockedSettings = busy || resuming;
  const showRecent = !initialError && !saved.attempt && !saved.workflow && !saved.job;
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
            disabled={busy || Boolean(saved.upload || saved.project || saved.workflow || initialError)}
            onChange={(event) => { setFile(event.target.files?.[0] ?? null); setError(null); setUploadPercent(0); }} />
          {project ? <p className="text-sm text-muted">Project: {project.name}</p> : null}
          {account ? <p className="text-xs text-muted" data-testid="clip-plan-limits">
            {account.plan} plan: {account.limits.max_upload_seconds ? `up to ${account.limits.max_upload_seconds} seconds per recording; ` : ""}
            {account.limits.max_upload_bytes ? `${Math.floor(account.limits.max_upload_bytes / 1024 / 1024)} MB per upload; ` : ""}
            clips up to {maxSeconds} seconds.
          </p> : <p className="text-xs text-muted">Plan limits could not be loaded. The server checks your upload and clip limits.</p>}
          <Link href="/settings#billing" className="text-sm font-medium text-ink underline underline-offset-4">View usage and subscription</Link>
          {!hasSource || file ? <label className="flex items-start gap-2 text-sm text-muted">
            <input type="checkbox" checked={rights} onChange={(event) => setRights(event.target.checked)} disabled={busy} className="mt-1" />
            I own this recording or have permission to edit and publish clips from it.
          </label> : null}
          <p className="text-xs text-muted">{saved.attempt && !saved.durable
            ? "This older attempt needs the page open until clip submission. Reopen its link to resume."
            : "After the batch is accepted, transcription and clipping continue on the server. Return to Recent batches or reopen its link to review the clips."}</p>
        </div>
        <fieldset className="grid grid-cols-2 gap-4" disabled={lockedSettings || Boolean(initialError)}>
          <legend className="sr-only">Clip preferences</legend>
          <label className="space-y-1 text-sm">Number of clips<input aria-label="Number of clips" type="number" min={1} max={10} step={1} value={settings.count} onChange={(e) => changeSetting({ count: Number(e.target.value) })} className={input} /></label>
          <label className="space-y-1 text-sm">Caption style<select aria-label="Caption style" value={settings.caption_style ?? "none"} onChange={(e) => changeSetting({ caption_style: e.target.value === "none" ? null : e.target.value })} className={input}>
            {!styles.some((style) => style.id === "pop") ? <option value="pop">Pop</option> : null}
            {settings.caption_style && settings.caption_style !== "pop" && !styles.some((style) => style.id === settings.caption_style)
              ? <option value={settings.caption_style}>{settings.caption_style} (saved style)</option> : null}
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
        <button className={button.primary} type="button" onClick={start} disabled={busy || cancelling || !hasSource || Boolean(file && !rights) || Boolean(validation) || waiting || Boolean(initialError)}>
          {busy ? "Working…" : terminalFailure ? "Retry failed batch" : completedBatch ? "Create another batch" : resuming ? "Resume attempt" : "Create clips"}
        </button>
        {workflow && clipWorkflowActive(workflow) ? <button className={button.secondary} type="button" onClick={() => void cancelWorkflow()}
          disabled={cancelling || cancelSubmitted || workflow.cancel_pending}>{cancelling || cancelSubmitted || workflow.cancel_pending ? "Cancellation requested" : "Cancel batch"}</button> : null}
        {(saved.upload || saved.project || saved.workflow || initialError) && !busy ? <a href="/clips" className={button.secondary}>New recording</a> : null}
        {waiting ? <span className="text-sm text-muted">Retry in {Math.max(1, Math.ceil((retryAt - now) / 1000))} seconds.</span> : null}
      </div>
    </section>
    {error && error !== initialError ? <Notice title="Clipping needs attention">{error}</Notice> : null}
    {(busy || job || workflow) ? <section className={`${card} space-y-3 p-5`} aria-label="Clipping progress" aria-live="polite">
      <h2 className="font-semibold">{phase}</h2>
      {phase.startsWith("Uploading") ? <progress aria-label="Upload progress" max={100} value={uploadPercent} className="w-full" /> : null}
      {job && busy ? <><p className="text-sm text-muted">{job.detail || (job.status === "queued" ? "Waiting for a worker" : job.stage || "Processing")}</p><progress aria-label="Job progress" max={1} value={Math.min(1, Math.max(0, job.progress))} className="w-full" /></> : null}
      {workflow?.state === "waiting" && workflow.error ? <p className="text-sm text-muted">{workflow.error}</p> : null}
      {workflow && clipWorkflowActive(workflow) && (cancelSubmitted || workflow.cancel_pending) ? <p className="text-sm text-muted">Cancellation is requested. Processing resources are released when the server confirms the terminal state.</p> : null}
      {job?.status === "succeeded" && clips.length ? <p className="text-sm text-muted">{clips.length} {clips.length === 1 ? "clip" : "clips"} ready. Review the framing and captions before publishing.</p> : null}
    </section> : null}
    {showRecent ? <section className={`${card} space-y-3 p-5`} aria-label="Recent clipping batches">
      <h2 className="font-semibold">Recent batches</h2>
      {recentError ? <p role="status" className="text-sm text-muted">{recentError} <button type="button" className="underline" onClick={() => void loadRecent()}>Retry history</button></p> : null}
      {!recent.length && !recentLoading && !recentError ? <p className="text-sm text-muted">Accepted clipping batches will appear here.</p> : null}
      {recent.length ? <ul className="space-y-2">{recent.map((row) => <li key={row.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-line py-2">
        <div className="text-sm"><time dateTime={row.created_at}>{new Date(row.created_at).toLocaleString()}</time>
          <p className="text-xs text-muted">{row.settings.count} requested · {row.cancel_pending ? "Cancellation requested" : row.state} · {row.id.slice(0, 8)}</p></div>
        <a href={`/clips?workflow=${row.id}`} className={button.secondary} aria-label={`Open batch ${row.id.slice(0, 8)}`}>Open batch</a>
      </li>)}</ul> : null}
      {recentMore ? <button type="button" className={button.secondary} disabled={recentLoading} onClick={() => void loadRecent(recent.at(-1)?.id)}>Load older batches</button> : null}
      {recentLoading ? <p role="status" className="text-sm text-muted">Loading batches…</p> : null}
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
