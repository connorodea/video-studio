import type { Job } from "./types";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const STYLE = /^[a-z0-9-]{1,32}$/;

export const isStudioId = (value: unknown): value is string => typeof value === "string" && UUID.test(value);

export function isClippingAttemptKey(value: string | null, stage: "create" | "transcribe" | "render"): value is string {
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
  if (segments.length === 3 && method === "POST" && ["transcribe", "clips"].includes(segments[2])) {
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
  if (out.createKey && (!out.upload || !out.attempt || out.createRequested)) throw new Error("This clipping link has an invalid project creation checkpoint.");
  if (query.get("name")) out.name = query.get("name")!.slice(0, 200);
  return out;
}

export function clipCheckpointUrl(checkpoint: ClipCheckpoint): string {
  const query = new URLSearchParams();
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
