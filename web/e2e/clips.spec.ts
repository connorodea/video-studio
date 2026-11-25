import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

// Browser contract tests use a controlled API. Real renderer quality belongs to the API/media suite.
const uploadId = "10000000-0000-4000-8000-000000000001";
const projectId = "20000000-0000-4000-8000-000000000002";
const transcribeId = "30000000-0000-4000-8000-000000000003";
const clipId = "40000000-0000-4000-8000-000000000004";
const firstWorkflow = "50000000-0000-4000-8000-000000000001";
let media: Buffer;

test.beforeAll(() => {
  const directory = mkdtempSync(join(tmpdir(), "clipping-browser-"));
  try {
    const path = join(directory, "preview.mp4");
    execFileSync("ffmpeg", ["-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=180x320:r=15:d=1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path]);
    media = readFileSync(path);
  } finally { rmSync(directory, { recursive: true, force: true }); }
});

test.beforeEach(async ({ context, baseURL }) => {
  await context.addCookies([{ name: "vs_key", value: "synthetic-clipping-test-key", url: baseURL! }]);
});

function job(kind: "studio_transcribe" | "studio_clips", status = "succeeded") {
  return {
    id: kind === "studio_transcribe" ? transcribeId : clipId,
    kind, options: { project_id: projectId }, topic: "Interview", template: "pop", status,
    stage: status === "succeeded" ? "done" : "queued", progress: status === "succeeded" ? 1 : 0,
    error: null, detail: null, attempts: 1,
    result: status === "succeeded" && kind === "studio_clips" ? {
      kind, project_id: projectId, clips: [
        { file: "clip-1.mp4", start_ms: 0, end_ms: 20000, duration_ms: 20000, score: 2, text: "First excerpt", reasons: ["Complete thought"] },
        { file: "clip-2.mp4", start_ms: 20000, end_ms: 45000, duration_ms: 25000, score: 9, text: "Second excerpt", reasons: ["Clear opening"] },
      ],
    } : null,
  };
}

async function mockClipping(page: Page, options: { rateLimit?: boolean; lostCreate?: "before" | "after"; legacyProject?: boolean; failTranscription?: boolean; lostClipResponse?: boolean; holdHandoff?: boolean; loseCompletedJob?: boolean } = {}) {
  const state = { transcribed: false, projectCreated: options.legacyProject ?? false, creates: 0, createPosts: 0, createKeys: [] as string[], createBodies: [] as unknown[], transcriptions: 0, renders: 0, keys: [] as string[], settings: [] as unknown[], limited: options.rateLimit ?? false, lostClipResponse: options.lostClipResponse ?? false, lostCreate: options.lostCreate, workflowPosts: 0, holdHandoff: options.holdHandoff ?? false, cancellations: 0, loseCompletedJob: options.loseCompletedJob ?? false };
  type MockWorkflow = {
    id: string; project_id: string; state: string; transcribe_job_id: string | null; clips_job_id: string | null;
    error: string | null; cancel_pending: boolean; created_at: string; settings: unknown;
  };
  const workflows = new Map<string, MockWorkflow>();
  const project = () => ({ id: projectId, name: "interview.mp4", status: state.transcribed ? "ready" : "needs_transcript", words: state.transcribed ? 120 : 0, upload_id: uploadId, duration_ms: 60000 });
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const json = (data: unknown, status = 200, headers?: Record<string, string>) => route.fulfill({ status, json: data, headers });
    if (path === "/api/uploads" || path.startsWith(`/api/uploads/${uploadId}`)) {
      return json({ id: uploadId, status: path.endsWith("/complete") ? "ready" : "pending", received_bytes: req.method() === "PATCH" ? req.postDataBuffer()?.length ?? 0 : 0, size_bytes: 8, chunk_size: 1024, max_bytes: 1048576, max_duration_s: 120, duration_ms: 60000, width: 1280, height: 720, error: null });
    }
    if (path === "/api/studio/projects" && req.method() === "POST") {
      state.createPosts += 1;
      const key = req.headers()["idempotency-key"];
      state.createKeys.push(key);
      state.createBodies.push(req.postDataJSON());
      if (!/^clips-create-[0-9a-f-]{36}$/.test(key ?? "")) return json({ error: "Missing creation key" }, 400);
      const loss = state.lostCreate;
      state.lostCreate = undefined;
      if (loss === "before") return json({ error: "Request was lost before creation" }, 502);
      if (!state.projectCreated) { state.creates += 1; state.projectCreated = true; }
      else if (state.createKeys[0] !== key) return json({ error: "Duplicate creation attempt" }, 409);
      if (loss === "after") return json({ error: "Response was lost after creation" }, 502);
      return json(project(), 201);
    }
    if (path === "/api/studio/projects" && req.method() === "GET") return json(state.projectCreated ? [project()] : []);
    if (path === `/api/studio/projects/${projectId}`) return json(project());
    if (path === `/api/studio/projects/${projectId}/clip-workflows` && req.method() === "POST") {
      state.workflowPosts += 1;
      const key = req.headers()["idempotency-key"];
      state.keys.push(key);
      if (!/^clips-workflow-[0-9a-f-]{36}$/.test(key ?? "")) return json({ error: "Missing workflow key" }, 400);
      if (state.limited) { state.limited = false; return json({ detail: "Concurrent job limit reached." }, 429, { "Retry-After": "1" }); }
      const existing = workflows.get(key);
      if (existing) return json(existing, 202);
      const id = workflows.size ? `50000000-0000-4000-8000-${String(workflows.size + 1).padStart(12, "0")}` : firstWorkflow;
      const row: MockWorkflow = { id, project_id: projectId, state: state.transcribed ? "clipping" : "transcribing",
        transcribe_job_id: state.transcribed ? null : transcribeId, clips_job_id: state.transcribed ? clipId : null,
        error: null, cancel_pending: false, created_at: "2026-11-25T12:00:00Z", settings: req.postDataJSON() };
      workflows.set(key, row);
      state.settings.push(row.settings);
      if (state.transcribed) state.renders += 1;
      else state.transcriptions += 1;
      if (state.lostClipResponse) { state.lostClipResponse = false; return json({ error: "Workflow response was lost after acceptance." }, 502); }
      return json(row, 202);
    }
    if (path === "/api/studio/clip-workflows" && req.method() === "GET") return json([...workflows.values()].reverse());
    if (path.startsWith("/api/studio/clip-workflows/")) {
      const id = path.split("/")[4];
      const row = [...workflows.values()].find((item) => item.id === id);
      if (!row) return json({ detail: "clipping workflow not found" }, 404);
      if (path.endsWith("/cancel") && req.method() === "POST") {
        state.cancellations += 1;
        if (["transcribing", "waiting", "clipping"].includes(row.state)) row.state = "cancelled";
        return json(row);
      }
      if (req.method() !== "GET") return json({ detail: "Unexpected method" }, 405);
      if (row.state === "transcribing" || row.state === "waiting") {
        if (options.failTranscription) { row.state = "failed"; row.error = "No audible speech was found."; }
        else if (state.holdHandoff) { state.transcribed = true; row.state = "waiting"; }
        else { state.transcribed = true; row.state = "clipping"; row.clips_job_id = clipId; state.renders += 1; }
      } else if (row.state === "clipping") row.state = "succeeded";
      return json(row);
    }
    if (path === `/api/studio/projects/${projectId}/transcribe`) {
      state.transcriptions += 1; state.keys.push(req.headers()["idempotency-key"]);
      return json(job("studio_transcribe", "queued"), 202);
    }
    if (path === `/api/jobs/${transcribeId}`) {
      if (options.failTranscription) return json({ ...job("studio_transcribe", "failed"), error: "No audible speech was found." });
      state.transcribed = true;
      return json(job("studio_transcribe"));
    }
    if (path === `/api/studio/projects/${projectId}/clips`) {
      state.renders += 1; state.keys.push(req.headers()["idempotency-key"]); state.settings.push(req.postDataJSON());
      if (state.limited) { state.limited = false; return json({ detail: "Concurrent job limit reached." }, 429, { "Retry-After": "1" }); }
      if (state.lostClipResponse) { state.lostClipResponse = false; return json({ error: "Clip response was lost after acceptance." }, 502); }
      return json(job("studio_clips", "queued"), 202);
    }
    if (path === `/api/jobs/${clipId}`) {
      if (state.loseCompletedJob && [...workflows.values()].some((row) => row.state === "succeeded")) {
        state.loseCompletedJob = false;
        return json({ detail: "Clip result lookup temporarily unavailable." }, 502);
      }
      return json(job("studio_clips"));
    }
    if (path === `/api/jobs/${clipId}/files`) return json({ expires_in: 900, files: { "clip-1.mp4": "/api/media/one", "clip-2.mp4": "https://storage.example/signed-two", "clips.json": "/api/media/metadata" } });
    if (path.startsWith(`/api/jobs/${clipId}/clips/`)) return route.fulfill({ status: 200, contentType: "video/mp4", body: media });
    return json({ detail: "Unexpected request in clipping test" }, 404);
  });
  return state;
}

async function begin(page: Page, preferences?: { count: string; min: string; max: string; style: string }) {
  await page.goto("/clips");
  await page.getByLabel("Video recording", { exact: true }).setInputFiles({ name: "interview.mp4", mimeType: "video/mp4", buffer: Buffer.from("recording") });
  await page.getByRole("checkbox", { name: /I own this recording/ }).check();
  if (preferences) {
    await page.getByLabel("Number of clips", { exact: true }).fill(preferences.count);
    await page.getByLabel("Minimum seconds", { exact: true }).fill(preferences.min);
    await page.getByLabel("Maximum seconds", { exact: true }).fill(preferences.max);
    await page.getByLabel("Caption style", { exact: true }).selectOption(preferences.style);
  }
  await page.getByRole("button", { name: "Create clips", exact: true }).click();
}

test("upload, transcribe and render a batch; refreshing restores downloads without duplicate jobs", async ({ page }) => {
  const state = await mockClipping(page);
  await begin(page, { count: "5", min: "10", max: "45", style: "none" });
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  await expect(page.locator("article").first().getByRole("heading")).toHaveText("clip-2.mp4");
  await expect(page.getByRole("link", { name: "Download clip-2.mp4" })).toHaveAttribute("href", `/api/jobs/${clipId}/clips/clip-2.mp4?download=1`);
  await expect(page.locator("article").first().locator("video")).toHaveAttribute("src", `/api/jobs/${clipId}/clips/clip-2.mp4`);
  expect(state.creates).toBe(1); expect(state.transcriptions).toBe(1); expect(state.renders).toBe(1);
  expect(state.settings).toEqual([{ count: 5, min_seconds: 10, max_seconds: 45, caption_style: null }]);
  await page.reload();
  await expect(page.getByRole("link", { name: "Download clip-2.mp4" })).toBeVisible();
  await expect(page.getByLabel("Number of clips", { exact: true })).toHaveValue("5");
  await expect(page.getByLabel("Minimum seconds", { exact: true })).toHaveValue("10");
  await expect(page.getByLabel("Maximum seconds", { exact: true })).toHaveValue("45");
  await expect(page.getByLabel("Caption style", { exact: true })).toHaveValue("none");
  expect(state.creates).toBe(1); expect(state.transcriptions).toBe(1); expect(state.renders).toBe(1);
});

for (const loss of ["before", "after"] as const) {
  test(`project creation recovers a lost ${loss}-commit response after reload with the same key`, async ({ page }) => {
    const state = await mockClipping(page, { lostCreate: loss });
    await begin(page);
    await expect(page.getByRole("alert")).toContainText(loss === "before" ? "Request was lost before creation" : "Response was lost after creation");
    expect(state.creates).toBe(loss === "before" ? 0 : 1);
    const checkpoint = new URL(page.url()).searchParams;
    expect(state.createKeys).toEqual([`clips-create-${checkpoint.get("createKey")}`]);
    expect(checkpoint.get("upload")).toBe(uploadId);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
    expect(state.creates).toBe(1);
    expect(state.createPosts).toBe(2);
    expect(new Set(state.createKeys).size).toBe(1);
    expect(state.createBodies).toEqual([state.createBodies[0], state.createBodies[0]]);
    expect(state.transcriptions).toBe(1);
    expect(state.renders).toBe(1);
    expect(new URL(page.url()).searchParams.has("createKey")).toBe(false);
  });
}

for (const exists of [true, false]) {
  test(`legacy unkeyed creation ${exists ? "recovers the exact project" : "does not risk a duplicate POST"}`, async ({ page }) => {
    const state = await mockClipping(page, { legacyProject: exists });
    const query = new URLSearchParams({ upload: uploadId, attempt: transcribeId, create: "1", name: "interview.mp4" });
    await page.goto(`/clips?${query}`);
    if (exists) await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
    else await expect(page.getByRole("alert")).toContainText("older project creation could not be confirmed");
    expect(state.createPosts).toBe(0);
    if (!exists) expect(state.renders).toBe(0);
  });
}

test("a quota response preserves the source and retries the same clip attempt", async ({ page }) => {
  const state = await mockClipping(page, { rateLimit: true });
  await begin(page);
  await expect(page.getByRole("alert")).toContainText("Concurrent job limit reached");
  const resume = page.getByRole("button", { name: "Resume attempt" });
  await expect(resume).toBeEnabled();
  await resume.click();
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  expect(state.transcriptions).toBe(1);
  expect(state.creates).toBe(1);
  expect(state.keys.filter((key) => key.startsWith("clips-workflow-"))).toEqual([state.keys[0], state.keys[0]]);
});

test("failed transcription never submits a clip job and gives a recoverable error", async ({ page }) => {
  const state = await mockClipping(page, { failTranscription: true });
  await begin(page);
  await expect(page.getByRole("alert")).toContainText("No audible speech was found");
  await expect(page.getByRole("button", { name: "Retry failed batch" })).toBeEnabled();
  expect(state.renders).toBe(0);
});

test("a lost workflow acceptance response retries with the same key", async ({ page }) => {
  const state = await mockClipping(page, { lostClipResponse: true });
  await begin(page);
  await expect(page.getByRole("alert")).toContainText("Workflow response was lost after acceptance");
  expect(new URL(page.url()).searchParams.get("flow")).toBe("1");
  await page.reload();
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  const keys = state.keys.filter((key) => key.startsWith("clips-workflow-"));
  expect(keys).toHaveLength(2);
  expect(new Set(keys).size).toBe(1);
  expect(state.transcriptions).toBe(1);
  expect(state.creates).toBe(1);
});

test("a late refresh from an old batch cannot replace the next batch's downloads", async ({ page }) => {
  await mockClipping(page);
  await begin(page);
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  let arrived: () => void = () => {};
  const requested = new Promise<void>((resolve) => { arrived = resolve; });
  let first = true;
  await page.route(`**/api/jobs/${clipId}/files`, async (route) => {
    if (!first) return route.fallback();
    first = false;
    arrived();
    await held;
    await route.fulfill({ json: { expires_in: 900, files: { "clip-99.mp4": "/api/media/old-batch" } } }).catch(() => {});
  });
  await page.getByRole("button", { name: "Refresh downloads" }).click();
  await requested;
  await page.getByRole("button", { name: "Create another batch" }).click();
  await expect(page.getByRole("heading", { name: "Rendering your clips" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  release();
  await expect(page.getByRole("button", { name: "Refresh downloads" })).toBeEnabled();
  await expect(page.getByRole("link", { name: "Download clip-2.mp4" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Download clip-99.mp4" })).toHaveCount(0);
});

test("malformed clipping links cannot start a request", async ({ page }) => {
  const state = await mockClipping(page);
  await page.goto("/clips?project=../../private");
  await expect(page.getByRole("alert")).toContainText("invalid project ID");
  await expect(page.getByRole("button", { name: "Create clips" })).toBeDisabled();
  expect(state.creates).toBe(0); expect(state.renders).toBe(0);
});


test("accepted batches can be reopened from server history after leaving the page", async ({ page }) => {
  const state = await mockClipping(page, { holdHandoff: true });
  await begin(page, { count: "5", min: "10", max: "45", style: "none" });
  await expect(page.getByRole("heading", { name: "Waiting for clip capacity" })).toBeVisible();
  expect(new URL(page.url()).searchParams.get("workflow")).toBe(firstWorkflow);
  await page.goto("/clips");
  await page.getByRole("link", { name: "Open batch 50000000" }).click();
  await expect(page.getByRole("heading", { name: "Waiting for clip capacity" })).toBeVisible();
  await expect(page.getByLabel("Number of clips", { exact: true })).toHaveValue("5");
  state.holdHandoff = false;
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  expect(state.workflowPosts).toBe(1);
  expect(state.transcriptions).toBe(1);
  expect(state.renders).toBe(1);
});

test("cancelling the handoff stops the native workflow without submitting clips", async ({ page }) => {
  const state = await mockClipping(page, { holdHandoff: true });
  await begin(page);
  await expect(page.getByRole("heading", { name: "Waiting for clip capacity" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel batch" }).click();
  await expect(page.getByRole("heading", { name: "Clipping cancelled" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry failed batch" })).toBeEnabled();
  expect(state.cancellations).toBe(1);
  expect(state.workflowPosts).toBe(1);
  expect(state.renders).toBe(0);
});


test("a successful workflow with a temporarily unavailable native result resumes without another admission", async ({ page }) => {
  const state = await mockClipping(page, { loseCompletedJob: true });
  await begin(page);
  await expect(page.getByRole("alert")).toContainText("Clip result lookup temporarily unavailable.");
  await expect(page.getByRole("button", { name: "Create another batch" })).toHaveCount(0);
  await page.getByRole("button", { name: "Resume attempt" }).click();
  await expect(page.getByRole("heading", { name: "Your clips are ready" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Download clip-2.mp4" })).toBeVisible();
  expect(state.workflowPosts).toBe(1);
  expect(state.renders).toBe(1);
});
