import { expect, test } from "@playwright/test";
import {
  DEFAULT_CLIP_SETTINGS, clipCheckpointUrl, clipMediaTarget, clipProjectId, clipSettingsFromJob, isStudioId, parseClipResults,
  isClippingAttemptKey, parseProject, readClipCheckpoint, recoverLegacyClipProject, retryAfterSeconds, safeClipUrl, studioProxyPath,
  validateClipSettings,
} from "../lib/clips";
import type { Job } from "../lib/types";

const project = "12345678-1234-1234-1234-123456789abc";
const job = "23456789-1234-1234-1234-123456789abc";
const attempt = "34567890-1234-1234-1234-123456789abc";

test("Studio proxy permits only the clipping workspace routes", () => {
  expect(studioProxyPath("GET", ["projects"])).toBe("/v1/studio/projects?limit=100");
  expect(studioProxyPath("GET", ["projects"], new URLSearchParams(`upload_id=${project}`))).toBe(`/v1/studio/projects?limit=100&upload_id=${project}`);
  expect(studioProxyPath("GET", ["projects"], new URLSearchParams("upload_id=../../other"))).toBeNull();
  expect(studioProxyPath("GET", ["projects"], new URLSearchParams("limit=10&limit=100"))).toBeNull();
  expect(studioProxyPath("POST", ["projects"])).toBe("/v1/studio/projects");
  expect(studioProxyPath("GET", ["projects", project])).toBe(`/v1/studio/projects/${project}`);
  for (const stage of ["transcribe", "clips"]) {
    expect(studioProxyPath("POST", ["projects", project, stage])).toBe(`/v1/studio/projects/${project}/${stage}`);
    expect(studioProxyPath("GET", ["projects", project, stage])).toBeNull();
  }
  for (const segments of [["projects", ".."], ["projects", `${project}/clips`], ["projects", "%2e%2e"], ["projects", project, "render"], ["usage"], ["projects", project, "clips", "extra"]]) {
    expect(studioProxyPath("POST", segments)).toBeNull();
  }
  expect(studioProxyPath("DELETE", ["projects", project])).toBeNull();
  expect(studioProxyPath("GET", ["projects"], new URLSearchParams("limit=0"))).toBeNull();
  expect(studioProxyPath("GET", ["projects"], new URLSearchParams("limit=101"))).toBeNull();
  expect(studioProxyPath("GET", ["projects"], new URLSearchParams("tenant=other"))).toBeNull();
  expect(studioProxyPath("POST", ["projects", project, "clips"], new URLSearchParams("anything=true"))).toBeNull();
});

test("clip preferences reject invalid lengths, counts, and limits", () => {
  expect(validateClipSettings(DEFAULT_CLIP_SETTINGS, 60)).toBeNull();
  expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, caption_style: null })).toBeNull();
  for (const count of [0, 11, 1.5, NaN]) expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, count })).toBeTruthy();
  for (const min_seconds of [4, 121, NaN, 20.5]) expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, min_seconds })).toBeTruthy();
  for (const max_seconds of [9, 181, Infinity, 60.5]) expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, max_seconds })).toBeTruthy();
  expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, min_seconds: 60 })).toContain("greater");
  expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, max_seconds: 61 }, 60)).toContain("plan");
  expect(validateClipSettings({ ...DEFAULT_CLIP_SETTINGS, caption_style: "../private" })).toContain("style");
});

test("reloading preserves project, stage, job, settings and the idempotent attempt", () => {
  const before = { project, job, attempt, stage: "transcribe" as const, settings: { count: 5, min_seconds: 10, max_seconds: 45, caption_style: null }, name: "A & B interview" };
  const url = new URL(clipCheckpointUrl(before), "https://studio.example");
  expect(url.pathname).toBe("/clips");
  expect(readClipCheckpoint(url.searchParams)).toEqual(before);
  const ambiguous = { upload: project, attempt, createRequested: true, settings: DEFAULT_CLIP_SETTINGS };
  expect(readClipCheckpoint(new URL(clipCheckpointUrl(ambiguous), "https://studio.example").searchParams)).toEqual(ambiguous);
  const keyed = { upload: project, attempt, createKey: job, name: "Interview", settings: DEFAULT_CLIP_SETTINGS };
  expect(readClipCheckpoint(new URL(clipCheckpointUrl(keyed), "https://studio.example").searchParams)).toEqual(keyed);
});

test("creation and job keys are UUIDs scoped to the intended operation", () => {
  for (const stage of ["create", "transcribe", "render"] as const) {
    expect(isClippingAttemptKey(`clips-${stage}-${attempt}`, stage)).toBe(true);
    expect(isClippingAttemptKey(`clips-${stage}-${"-".repeat(36)}`, stage)).toBe(false);
    expect(isClippingAttemptKey(`clips-other-${attempt}`, stage)).toBe(false);
    expect(isClippingAttemptKey(null, stage)).toBe(false);
  }
  expect(isClippingAttemptKey(`clips-create-${attempt}`, "render")).toBe(false);
});

test("legacy project recovery requires one exact match and refuses ambiguous or truncated lists", () => {
  const candidate = { id: project, name: "Interview", status: "ready", words: 20, upload_id: job };
  expect(recoverLegacyClipProject([candidate], job, "Interview")?.id).toBe(project);
  expect(recoverLegacyClipProject([], job, "Interview")).toBeNull();
  expect(recoverLegacyClipProject([candidate], job, "Other")).toBeNull();
  expect(recoverLegacyClipProject([candidate], attempt, "Interview")).toBeNull();
  expect(recoverLegacyClipProject([candidate, { ...candidate, id: attempt }], job, "Interview")).toBeNull();
  expect(recoverLegacyClipProject([candidate, ...Array(99).fill(null)], job, "Interview")).toBeNull();
});

test("invalid recovery links never become API paths or rendering settings", () => {
  for (const query of ["job=../../keys", "project=bad", "attempt=hello", "stage=publish", "count=0", "max=NaN", "style=../file", "createKey=bad", `createKey=${attempt}`, `createKey=${attempt}&upload=${project}&attempt=${job}&create=1`]) {
    expect(() => readClipCheckpoint(new URLSearchParams(query))).toThrow();
  }
  expect(isStudioId(`${project}/clips`)).toBe(false);
  expect(readClipCheckpoint(new URLSearchParams(`job=${job}`)).job).toBe(job);
});

test("clip results retain filename mapping when ranking and reject unsafe or malformed rows", () => {
  const low = { file: "clip-1.mp4", start_ms: 1000, end_ms: 11000, duration_ms: 10000, score: 1, reasons: ["complete thought"], text: "First" };
  const high = { ...low, file: "clip-2.mp4", start_ms: 15000, end_ms: 35000, duration_ms: 20000, score: 3, text: "Second" };
  const result = parseClipResults({ clips: [low, high, { ...high }, { ...low, file: "../secret.mp4" }, { ...low, file: "clip-3.mp4", score: NaN }, { ...low, file: "clip-4.mp4", end_ms: 0 }] });
  expect(result).toEqual([high, low]);
  const links = { "clip-1.mp4": "/api/media/one", "clip-2.mp4": "/api/media/two" };
  expect(result.map((clip) => links[clip.file as keyof typeof links])).toEqual(["/api/media/two", "/api/media/one"]);
  expect(parseClipResults({ clips: [] })).toEqual([]);
  expect(parseClipResults(null)).toEqual([]);
});

test("media links cannot execute script or leak through credentials", () => {
  expect(safeClipUrl("/api/media/signed.token")).toBe("/api/media/signed.token");
  expect(safeClipUrl("https://cdn.example/clip.mp4?signature=xyz")).toBe("https://cdn.example/clip.mp4?signature=xyz");
  expect(safeClipUrl("http://localhost:3100/v1/media/token", "http://localhost:3100")).toBe("/v1/media/token");
  for (const url of ["javascript:alert(1)", "data:text/html,hello", "//other.example/clip", "https://user:password@example.com/clip", "http://untrusted.example/clip", "/api/media/\\evil"]) expect(safeClipUrl(url)).toBeNull();
});

test("project parsing and job recovery validate API identifiers", () => {
  expect(parseProject({ id: project, name: "Interview", status: "ready", words: 300, upload_id: job, duration_ms: 60000 })?.upload_id).toBe(job);
  expect(parseProject({ id: project, name: "Interview", status: "ready", words: -1 })).toBeNull();
  expect(parseProject({ id: "../private", name: "Interview", status: "ready", words: 1 })).toBeNull();
  expect(clipProjectId({ options: { project_id: project } } as unknown as Job)).toBe(project);
  expect(clipProjectId({ result: { project_id: "wrong" } } as unknown as Job)).toBeNull();
  expect(clipSettingsFromJob({ kind: "studio_clips", options: { count: 4, min_seconds: 10, max_seconds: 45, caption_style: null } } as unknown as Job)).toEqual({ count: 4, min_seconds: 10, max_seconds: 45, caption_style: null });
  expect(clipSettingsFromJob({ kind: "studio_transcribe", options: {} } as unknown as Job)).toBeNull();
});

test("Retry-After supports both server forms without negative or invalid countdowns", () => {
  expect(retryAfterSeconds("12", 0)).toBe(12);
  expect(retryAfterSeconds("Thu, 01 Jan 1970 00:01:00 GMT", 0)).toBe(60);
  expect(retryAfterSeconds("Thu, 01 Jan 1970 00:00:00 GMT", 1000)).toBe(0);
  expect(retryAfterSeconds("invalid")).toBeNull();
  expect(retryAfterSeconds(null)).toBeNull();
});

test("clip streaming targets come from authenticated filenames with separate API and object-store credentials", () => {
  const files = {
    "clip-1.mp4": "http://private-api:8080/v1/media/signed.token",
    "clip-2.mp4": "https://bucket.example/tenant/clip-2.mp4?signature=secret",
    "clip-3.mp4": "http://169.254.169.254/latest/meta-data/",
    "clip-4.mp4": "https://user:password@bucket.example/clip-4.mp4",
    "clip-5.mp4": "javascript:alert(1)",
  };
  expect(clipMediaTarget(files, "clip-1.mp4")).toEqual({ kind: "api", path: "/v1/media/signed.token" });
  expect(clipMediaTarget(files, "clip-2.mp4")).toEqual({ kind: "object", url: files["clip-2.mp4"] });
  for (const filename of ["clip-3.mp4", "clip-4.mp4", "clip-5.mp4", "clip-6.mp4", "../../keys", "https://other.example/video.mp4"]) expect(clipMediaTarget(files, filename)).toBeNull();
  // A local signed-media path is resolved against the configured API, ignoring any untrusted hostname.
  expect(clipMediaTarget({ "clip-1.mp4": "https://other.example/v1/media/token" }, "clip-1.mp4")).toEqual({ kind: "api", path: "/v1/media/token" });
});
