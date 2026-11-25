import type { Job } from "./types";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const STYLE = /^[a-z0-9-]{1,32}$/;

export const isStudioId = (value: unknown): value is string => typeof value === "string" && UUID.test(value);

export function isClippingAttemptKey(value: string | null, stage: "create" | "transcribe" | "render" | "workflow"): value is string {
  const prefix = `clips-${stage}-`;
  return value !== null && value.startsWith(prefix) && isStudioId(value.slice(prefix.length));
}

export interface ClipSettings {
  count: number;
  min_seconds: number;
  max_seconds: number;
  caption_style: string | null;
}

export interface StudioProject {
  id: string;
  name: string;
  status: "needs_transcript" | "ready";
  words: number;
  upload_id: string | null;
  duration_ms: number | null;
}

export interface ClipResult {
  file: string;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  score: number;
  reasons: string[];
  text: string;
}

export interface ClipCheckpoint {
  upload?: string;
  name?: string;
  project?: string;
  job?: string;
  attempt?: string;
  stage?: "transcribe" | "clips";
  /** New attempts are server-owned; old unmarked attempts retain their native job keys. */
  durable?: boolean;
  workflow?: string;
  /** Stable UUID persisted before a new project POST; independent of render retries. */
  createKey?: string;
  /** Legacy links from before the server supported project-creation idempotency. */
  createRequested?: boolean;
  settings: ClipSettings;
}

export const DEFAULT_CLIP_SETTINGS: ClipSettings = { count: 3, min_seconds: 20, max_seconds: 60, caption_style: "pop" };

export function validateClipSettings(value: ClipSettings, maxVideoSeconds = 180): string | null {
  if (!Number.isInteger(value.count) || value.count < 1 || value.count > 10) return "Choose between 1 and 10 clips.";
  if (!Number.isInteger(value.min_seconds) || value.min_seconds < 5 || value.min_seconds > 120) return "Minimum length must be 5–120 whole seconds.";
  if (!Number.isInteger(value.max_seconds) || value.max_seconds < 10 || value.max_seconds > 180) return "Maximum length must be 10–180 whole seconds.";
  if (value.max_seconds <= value.min_seconds) return "Maximum length must be greater than minimum length.";
  if (value.max_seconds > maxVideoSeconds) return `Your plan allows clips up to ${maxVideoSeconds} seconds.`;
  if (value.caption_style !== null && (typeof value.caption_style !== "string" || !STYLE.test(value.caption_style))) return "Choose a valid caption style.";
  return null;
}

/** Only the JSON routes needed by the clipping workspace can reach the authenticated API. */
export function studioProxyPath(method: string, segments: string[], query = new URLSearchParams()): string | null {
  if (segments[0] === "clip-workflows") {
    if (segments.length === 1 && method === "GET") {
      for (const key of query.keys()) {
        if (!["limit", "project_id", "active_only", "before"].includes(key) || query.getAll(key).length !== 1) return null;
      }
      const limit = query.get("limit") ?? "20";
      if (!/^\d{1,3}$/.test(limit) || Number(limit) < 1 || Number(limit) > 100) return null;
      const forwarded = new URLSearchParams({ limit: String(Number(limit)) });
      for (const key of ["project_id", "before"]) {
        const value = query.get(key);
        if (value !== null) {
          if (!isStudioId(value)) return null;
          forwarded.set(key, value);
        }
      }
      const active = query.get("active_only");
      if (active !== null) {
        if (active !== "true" && active !== "false") return null;
        forwarded.set("active_only", active);
      }
      return `/v1/studio/clip-workflows?${forwarded}`;
    }
    if (query.size || !isStudioId(segments[1])) return null;
    if (segments.length === 2 && method === "GET") return `/v1/studio/clip-workflows/${segments[1]}`;
    if (segments.length === 3 && method === "POST" && segments[2] === "cancel") return `/v1/studio/clip-workflows/${segments[1]}/cancel`;
    return null;
  }
  if (segments[0] !== "projects") return null;
  if (segments.length === 1 && method === "POST" && !query.size) return "/v1/studio/projects";
  if (segments.length === 1 && method === "GET") {
    for (const key of query.keys()) if (!["limit", "upload_id"].includes(key) || query.getAll(key).length !== 1) return null;
    const limit = query.get("limit") ?? "100";
    if (!/^\d{1,3}$/.test(limit) || Number(limit) < 1 || Number(limit) > 100) return null;
    const upload = query.get("upload_id");
    if (upload !== null && !isStudioId(upload)) return null;
    return `/v1/studio/projects?limit=${Number(limit)}${upload ? `&upload_id=${upload}` : ""}`;
  }
  if (query.size || !isStudioId(segments[1])) return null;
  if (segments.length === 2 && method === "GET") return `/v1/studio/projects/${segments[1]}`;
  if (segments.length === 3 && method === "POST" && ["transcribe", "clips", "clip-workflows"].includes(segments[2])) {
    return `/v1/studio/projects/${segments[1]}/${segments[2]}`;
  }
  return null;
}

export function parseProject(value: unknown): StudioProject | null {
  if (!value || typeof value !== "object") return null;
  const p = value as Record<string, unknown>;
  if (!isStudioId(p.id) || typeof p.name !== "string" || !["needs_transcript", "ready"].includes(String(p.status))) return null;
  if (typeof p.words !== "number" || !Number.isInteger(p.words) || p.words < 0) return null;
  return { id: p.id, name: p.name, status: p.status as StudioProject["status"], words: p.words,
    upload_id: isStudioId(p.upload_id) ? p.upload_id : null,
    duration_ms: typeof p.duration_ms === "number" && Number.isFinite(p.duration_ms) ? p.duration_ms : null };
}

/** Unkeyed legacy POSTs cannot be safely replayed; only recover an unambiguous exact match. */
export function recoverLegacyClipProject(value: unknown, upload: string, name: string): StudioProject | null {
  if (!Array.isArray(value) || value.length >= 100) return null;
  const matches = value.map(parseProject).filter((p): p is StudioProject => p !== null && p.upload_id === upload && p.name === name);
  return matches.length === 1 ? matches[0] : null;
}

export function clipProjectId(job: Job): string | null {
  const options = job.options as Record<string, unknown> | null | undefined;
  const id = job.result?.project_id ?? options?.project_id;
  return isStudioId(id) ? id : null;
}

export function clipSettingsFromJob(job: Job): ClipSettings | null {
  const options = job.options as Record<string, unknown> | null | undefined;
  if (!options || job.kind !== "studio_clips") return null;
  const settings: ClipSettings = {
    count: options.count as number, min_seconds: options.min_seconds as number,
    max_seconds: options.max_seconds as number, caption_style: options.caption_style as string | null,
  };
  return validateClipSettings(settings) ? null : settings;
}

/** A heuristic score orders highlights; it is not a predicted view count or probability. */
export function parseClipResults(value: unknown): ClipResult[] {
  if (!value || typeof value !== "object") return [];
  const raw = (value as Record<string, unknown>).clips;
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const clips: ClipResult[] = [];
  for (const row of raw) {
    if (!row || typeof row !== "object") continue;
    const c = row as Record<string, unknown>;
    if (typeof c.file !== "string" || !/^clip-[1-9]\d*\.mp4$/.test(c.file) || seen.has(c.file)) continue;
    if (![c.start_ms, c.end_ms, c.duration_ms, c.score].every((n) => typeof n === "number" && Number.isFinite(n))) continue;
    if ((c.start_ms as number) < 0 || (c.end_ms as number) <= (c.start_ms as number) || (c.duration_ms as number) <= 0) continue;
    seen.add(c.file);
    clips.push({ file: c.file, start_ms: c.start_ms as number, end_ms: c.end_ms as number,
      duration_ms: c.duration_ms as number, score: c.score as number,
      reasons: Array.isArray(c.reasons) ? c.reasons.filter((r): r is string => typeof r === "string") : [],
      text: typeof c.text === "string" ? c.text : "" });
  }
  return clips.sort((a, b) => b.score - a.score || a.start_ms - b.start_ms);
}

export function safeClipUrl(value: unknown, origin?: string): string | null {
  if (typeof value !== "string") return null;
  if (value.startsWith("/api/media/") && !/[\\\r\n]/.test(value)) return value;
  try {
    const url = new URL(value);
    if (origin && url.origin === origin && ["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return `${url.pathname}${url.search}`;
    return url.protocol === "https:" && !url.username && !url.password ? value : null;
  } catch { return null; }
}

/** Resolve only a filename returned by the authenticated job-files API, never a browser-supplied URL. */
export function clipMediaTarget(files: unknown, filename: string): { kind: "api"; path: string } | { kind: "object"; url: string } | null {
  if (!/^clip-[1-9]\d*\.mp4$/.test(filename) || !files || typeof files !== "object" || Array.isArray(files)) return null;
  const href = (files as Record<string, unknown>)[filename];
  if (typeof href !== "string" || /[\\\r\n]/.test(href)) return null;
  try {
    const url = new URL(href, "https://studio-media.invalid");
    if (url.username || url.password || !["http:", "https:"].includes(url.protocol)) return null;
    if (/^\/v1\/media\/[A-Za-z0-9_.-]+$/.test(url.pathname)) return { kind: "api", path: `${url.pathname}${url.search}` };
    if (href.startsWith("https://") && url.hostname !== "studio-media.invalid") return { kind: "object", url: url.href };
  } catch { /* Malformed upstream metadata cannot become a fetch target. */ }
  return null;
}

export function readClipCheckpoint(query: URLSearchParams): ClipCheckpoint {
  const settings = { ...DEFAULT_CLIP_SETTINGS };
  const workflow = query.get("workflow");
  if (workflow !== null) {
    if (!isStudioId(workflow) || query.getAll("workflow").length !== 1) throw new Error("This clipping link has an invalid workflow ID.");
    for (const key of ["upload", "project", "job", "attempt", "stage", "createKey", "create", "flow", "name", "count", "min", "max", "style"]) {
      if (query.has(key)) throw new Error("This clipping link mixes a workflow with an unfinished attempt.");
    }
    return { workflow, durable: true, settings };
  }
  const flow = query.get("flow");
  if (flow !== null && (flow !== "1" || query.getAll("flow").length !== 1)) throw new Error("This clipping link has an invalid workflow mode.");
  for (const [key, param] of [["count", "count"], ["min_seconds", "min"], ["max_seconds", "max"]] as const) {
    if (query.has(param)) settings[key] = Number(query.get(param));
  }
  if (query.has("style")) settings.caption_style = query.get("style") === "none" ? null : query.get("style");
  const out: ClipCheckpoint = { settings };
  for (const key of ["upload", "project", "job", "attempt", "createKey"] as const) {
    const id = query.get(key);
    if (id !== null) {
      if (!isStudioId(id)) throw new Error(`This clipping link has an invalid ${key} ID.`);
      out[key] = id;
    }
  }
  const validation = validateClipSettings(settings);
  if (validation) throw new Error(validation);
  const stage = query.get("stage");
  if (stage === "transcribe" || stage === "clips") out.stage = stage;
  else if (stage !== null) throw new Error("This clipping link has an invalid stage.");
  if (query.get("create") === "1") out.createRequested = true;
  if (flow === "1") {
    if (out.job || out.stage || out.createRequested) throw new Error("This clipping link mixes native and durable attempts.");
    out.durable = true;
  }
  if (out.createKey && (!out.upload || !out.attempt || out.createRequested)) throw new Error("This clipping link has an invalid project creation checkpoint.");
  if (query.get("name")) out.name = query.get("name")!.slice(0, 200);
  return out;
}

export function clipCheckpointUrl(checkpoint: ClipCheckpoint): string {
  const query = new URLSearchParams();
  // Once accepted, the tenant-scoped workflow is the only recovery authority.
  // Settings (including retired styles), project and native pointers come from the API.
  if (checkpoint.workflow) {
    query.set("workflow", checkpoint.workflow);
    return `/clips?${query}`;
  }
  if (checkpoint.durable) query.set("flow", "1");
  for (const key of ["upload", "project", "job", "attempt", "stage", "name", "createKey"] as const) {
    if (checkpoint[key]) query.set(key, checkpoint[key]!);
  }
  if (checkpoint.createRequested) query.set("create", "1");
  query.set("count", String(checkpoint.settings.count));
  query.set("min", String(checkpoint.settings.min_seconds));
  query.set("max", String(checkpoint.settings.max_seconds));
  query.set("style", checkpoint.settings.caption_style ?? "none");
  return `/clips?${query}`;
}

export function retryAfterSeconds(value: string | null, now = Date.now()): number | null {
  if (!value) return null;
  const seconds = /^\d+$/.test(value) ? Number(value) : Math.ceil((Date.parse(value) - now) / 1000);
  return Number.isFinite(seconds) ? Math.max(0, seconds) : null;
}

const WORKFLOW_STATES = ["transcribing", "waiting", "clipping", "succeeded", "failed", "cancelled"] as const;
export type ClipWorkflowState = typeof WORKFLOW_STATES[number];

export interface ClipWorkflow {
  id: string;
  project_id: string;
  state: ClipWorkflowState;
  transcribe_job_id: string | null;
  clips_job_id: string | null;
  error: string | null;
  created_at: string;
  settings: ClipSettings;
  cancel_pending: boolean;
}

export function clipWorkflowActive(workflow: ClipWorkflow): boolean {
  return workflow.state === "transcribing" || workflow.state === "waiting" || workflow.state === "clipping";
}

export function parseClipWorkflow(value: unknown): ClipWorkflow | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  if (!isStudioId(row.id) || !isStudioId(row.project_id) || !WORKFLOW_STATES.includes(row.state as ClipWorkflowState)) return null;
  if (row.transcribe_job_id !== null && !isStudioId(row.transcribe_job_id)) return null;
  if (row.clips_job_id !== null && !isStudioId(row.clips_job_id)) return null;
  if ((row.state === "transcribing" || row.state === "waiting") && (!row.transcribe_job_id || row.clips_job_id !== null)) return null;
  if (row.state === "clipping" && !row.clips_job_id) return null;
  if (row.error !== null && typeof row.error !== "string") return null;
  if (typeof row.created_at !== "string" || !Number.isFinite(Date.parse(row.created_at)) || typeof row.cancel_pending !== "boolean") return null;
  if (!row.settings || typeof row.settings !== "object" || Array.isArray(row.settings)) return null;
  const saved = row.settings as Record<string, unknown>;
  if (saved.caption_style !== null && typeof saved.caption_style !== "string") return null;
  const settings = { count: saved.count as number, min_seconds: saved.min_seconds as number,
    max_seconds: saved.max_seconds as number, caption_style: saved.caption_style };
  // Historical settings are a display/recovery contract, not a new admission request.
  // In particular a retired caption style must not prevent a completed export.
  if (validateClipSettings({ ...settings, caption_style: null })) return null;
  return { id: row.id, project_id: row.project_id, state: row.state as ClipWorkflowState,
    transcribe_job_id: row.transcribe_job_id, clips_job_id: row.clips_job_id, error: row.error,
    created_at: row.created_at, settings, cancel_pending: row.cancel_pending };
}

export function parseClipWorkflowList(value: unknown): ClipWorkflow[] | null {
  if (!Array.isArray(value) || value.length > 100) return null;
  const rows: ClipWorkflow[] = [];
  const seen = new Set<string>();
  for (const item of value) {
    const row = parseClipWorkflow(item);
    if (!row || seen.has(row.id)) return null;
    seen.add(row.id);
    rows.push(row);
  }
  return rows;
}

interface WorkflowFollower {
  signal: AbortSignal;
  readWorkflow: (id: string) => Promise<unknown>;
  readJob: (id: string) => Promise<Job>;
  wait: () => Promise<void>;
  onWorkflow: (workflow: ClipWorkflow) => void;
  onJob: (job: Job | null) => void;
}

/** Follow authoritative server stages; never submit a second transcription or clip job from the browser. */
export async function followClipWorkflow(
  first: unknown, expected: { id?: string; projectId?: string }, io: WorkflowFollower,
): Promise<Job> {
  const requireWorkflow = (value: unknown, id?: string, projectId?: string): ClipWorkflow => {
    const row = parseClipWorkflow(value);
    if (!row) throw new Error("The server returned an invalid clipping workflow.");
    if ((id && row.id !== id) || (projectId && row.project_id !== projectId)) {
      throw new Error("The clipping workflow does not match this attempt.");
    }
    return row;
  };
  let row = requireWorkflow(first, expected.id, expected.projectId);
  const { id, project_id } = row;
  for (;;) {
    io.signal.throwIfAborted();
    io.onWorkflow(row);
    if (row.state === "failed" || row.state === "cancelled") {
      io.onJob(null);
      throw new Error(row.error || `This clipping workflow was ${row.state}.`);
    }
    if (row.state === "succeeded" && !row.clips_job_id) {
      io.onJob(null);
      throw new Error("The completed clipping workflow no longer has a clip job.");
    }
    const kind = row.state === "transcribing" ? "studio_transcribe" : "studio_clips";
    const jobId = row.state === "waiting" ? null : kind === "studio_transcribe" ? row.transcribe_job_id : row.clips_job_id;
    if (jobId) {
      const job = await io.readJob(jobId);
      io.signal.throwIfAborted();
      if (job.id !== jobId || clipProjectId(job) !== project_id || (job.kind ?? job.result?.kind) !== kind) {
        throw new Error("The native job does not match this clipping workflow.");
      }
      if (row.state === "succeeded" && job.status !== "succeeded") {
        io.onJob(null);
        throw new Error("The completed clipping workflow has no successful clip job.");
      }
      io.onJob(job);
      if (row.state === "succeeded") return job;
    } else {
      io.onJob(null);
    }
    await io.wait();
    io.signal.throwIfAborted();
    row = requireWorkflow(await io.readWorkflow(id), id, project_id);
  }
}
