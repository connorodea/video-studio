import { test } from "@playwright/test";
import assert from "node:assert/strict";
import {
  DEFAULT_CLIP_SETTINGS, clipCheckpointUrl, clipWorkflowActive, followClipWorkflow, isClippingAttemptKey,
  parseClipWorkflow, parseClipWorkflowList, readClipCheckpoint, studioProxyPath, type ClipWorkflow,
} from "../lib/clips";
import type { Job } from "../lib/types";

const project = "10000000-0000-4000-8000-000000000001";
const workflow = "20000000-0000-4000-8000-000000000002";
const transcribe = "30000000-0000-4000-8000-000000000003";
const clips = "40000000-0000-4000-8000-000000000004";
const other = "50000000-0000-4000-8000-000000000005";
const settings = { count: 5, min_seconds: 10, max_seconds: 45, caption_style: null };

function row(state: ClipWorkflow["state"], extra: Partial<ClipWorkflow> = {}): ClipWorkflow {
  return { id: workflow, project_id: project, state, transcribe_job_id: transcribe,
    clips_job_id: state === "clipping" || state === "succeeded" ? clips : null,
    error: null, created_at: "2026-11-25T12:00:00Z", settings, cancel_pending: false, ...extra };
}

function native(id: string, kind: "studio_transcribe" | "studio_clips", status: Job["status"] = "succeeded"): Job {
  return { id, kind, status, options: { project_id: project } } as unknown as Job;
}

test("workflow proxy admits only native start, list, status and cancellation", () => {
  assert.equal(studioProxyPath("POST", ["projects", project, "clip-workflows"]), `/v1/studio/projects/${project}/clip-workflows`);
  assert.equal(studioProxyPath("GET", ["clip-workflows"]), "/v1/studio/clip-workflows?limit=20");
  assert.equal(studioProxyPath("GET", ["clip-workflows"], new URLSearchParams({ limit: "5", project_id: project, before: other, active_only: "true" })),
    `/v1/studio/clip-workflows?limit=5&project_id=${project}&before=${other}&active_only=true`);
  assert.equal(studioProxyPath("GET", ["clip-workflows", workflow]), `/v1/studio/clip-workflows/${workflow}`);
  assert.equal(studioProxyPath("POST", ["clip-workflows", workflow, "cancel"]), `/v1/studio/clip-workflows/${workflow}/cancel`);
  for (const query of ["limit=0", "limit=101", "limit=1&limit=2", "before=../secret", "project_id=invalid", "active_only=maybe", "tenant=other"]) {
    assert.equal(studioProxyPath("GET", ["clip-workflows"], new URLSearchParams(query)), null);
  }
  for (const [method, path] of [["GET", ["clip-workflows", "../other"]], ["POST", ["clip-workflows"]],
    ["GET", ["clip-workflows", workflow, "cancel"]], ["POST", ["clip-workflows", workflow, "delete"]],
    ["POST", ["projects", project, "clip-workflows", "extra"]]] as const) {
    assert.equal(studioProxyPath(method, [...path]), null);
  }
  assert.equal(studioProxyPath("POST", ["clip-workflows", workflow, "cancel"], new URLSearchParams("tenant=other")), null);
  assert.equal(isClippingAttemptKey(`clips-workflow-${other}`, "workflow"), true);
  assert.equal(isClippingAttemptKey(`clips-render-${other}`, "workflow"), false);
});

test("durable intent is saved before POST and accepted receipts replace mutable URL settings", () => {
  const pending = { project, attempt: other, durable: true, settings };
  assert.deepEqual(readClipCheckpoint(new URL(clipCheckpointUrl(pending), "https://studio.example").searchParams), pending);
  assert.equal(clipCheckpointUrl({ ...pending, workflow }), `/clips?workflow=${workflow}`);
  assert.deepEqual(readClipCheckpoint(new URLSearchParams({ workflow })), { workflow, durable: true, settings: DEFAULT_CLIP_SETTINGS });
  const legacy = { project, attempt: other, settings, stage: "clips" as const };
  assert.deepEqual(readClipCheckpoint(new URL(clipCheckpointUrl(legacy), "https://studio.example").searchParams), legacy);
  for (const invalid of ["workflow=../secret", `workflow=${workflow}&workflow=${other}`, `workflow=${workflow}&job=${clips}`,
    `workflow=${workflow}&count=1`, `flow=1&job=${clips}`, "flow=0", "flow=1&flow=1"]) {
    assert.throws(() => readClipCheckpoint(new URLSearchParams(invalid)));
  }
});

test("workflow responses expose saved settings and enforce IDs, pointers and list identity", () => {
  const saved = row("waiting", { settings: { ...settings, caption_style: "retired style" }, cancel_pending: true });
  assert.deepEqual(parseClipWorkflow(saved), saved);
  assert.equal(clipWorkflowActive(saved), true);
  assert.equal(clipWorkflowActive(row("succeeded")), false);
  const removed = row("succeeded", { id: other, clips_job_id: null });
  assert.deepEqual(parseClipWorkflowList([saved, removed]), [saved, removed]);
  assert.equal(parseClipWorkflowList([saved, saved]), null);
  for (const invalid of [
    { ...saved, id: "../secret" }, { ...saved, state: "unknown" }, { ...saved, settings: null },
    { ...saved, settings: { ...settings, count: 0 } }, { ...saved, cancel_pending: "yes" },
    { ...saved, transcribe_job_id: null }, { ...row("clipping"), clips_job_id: null },
    { ...saved, created_at: "unknown" },
  ]) assert.equal(parseClipWorkflow(invalid), null);
});

test("following a server workflow traverses the handoff and loads only its native clip job", async () => {
  const states = [row("waiting"), row("clipping"), row("succeeded")];
  const observations: string[] = [], jobs: (string | null)[] = [];
  const result = await followClipWorkflow(row("transcribing"), { projectId: project }, {
    signal: new AbortController().signal,
    readWorkflow: async (id) => { assert.equal(id, workflow); return states.shift(); },
    readJob: async (id) => native(id, id === transcribe ? "studio_transcribe" : "studio_clips"),
    wait: async () => {},
    onWorkflow: (value) => observations.push(value.state),
    onJob: (value) => jobs.push(value?.id ?? null),
  });
  assert.equal(result.id, clips);
  assert.deepEqual(observations, ["transcribing", "waiting", "clipping", "succeeded"]);
  assert.deepEqual(jobs, [transcribe, null, clips, clips]);
});

test("terminal cancellation and failure never admit another native job", async () => {
  for (const state of ["failed", "cancelled"] as const) {
    const expected = "Server stopped the batch";
    await assert.rejects(followClipWorkflow(row("waiting"), { id: workflow }, {
      signal: new AbortController().signal,
      readWorkflow: async () => row(state, { error: expected }),
      readJob: async () => { throw new Error("unexpected job lookup"); },
      wait: async () => {},
      onWorkflow: () => {},
      onJob: (job) => assert.equal(job, null),
    }), { message: expected });
  }
});

test("workflow following rejects substituted receipts, wrong native jobs and aborts", async () => {
  const base = {
    signal: new AbortController().signal,
    readWorkflow: async () => row("succeeded"),
    readJob: async (id: string) => native(id, "studio_clips"),
    wait: async () => {},
    onWorkflow: () => {},
    onJob: () => {},
  };
  await assert.rejects(followClipWorkflow(row("succeeded"), { id: other }, base), /does not match this attempt/);
  await assert.rejects(followClipWorkflow(row("succeeded"), { projectId: other }, base), /does not match this attempt/);
  await assert.rejects(followClipWorkflow(row("clipping"), {}, { ...base, readWorkflow: async () => row("succeeded", { id: other }) }), /does not match this attempt/);
  for (const bad of [native(other, "studio_clips"), native(clips, "studio_transcribe"),
    { ...native(clips, "studio_clips"), options: { project_id: other } } as unknown as Job]) {
    await assert.rejects(followClipWorkflow(row("succeeded"), {}, { ...base, readJob: async () => bad }), /native job does not match/);
  }
  await assert.rejects(followClipWorkflow(row("succeeded"), {}, { ...base, readJob: async () => native(clips, "studio_clips", "running"), onJob: (job) => assert.equal(job, null) }), /no successful clip job/);
  await assert.rejects(followClipWorkflow(row("succeeded", { clips_job_id: null }), {}, { ...base, readJob: async () => { throw new Error("unexpected native lookup"); }, onJob: (job) => assert.equal(job, null) }), /no longer has a clip job/);
  const abort = new AbortController();
  await assert.rejects(followClipWorkflow(row("waiting"), {}, {
    ...base, signal: abort.signal, wait: async () => abort.abort(), readWorkflow: async () => { throw new Error("unexpected poll"); },
  }), { name: "AbortError" });
});
