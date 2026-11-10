import { expect, test } from "@playwright/test";
import {
  buildHomePrompt,
  hasForbiddenJargon,
  parseCatalogTypes,
  plainHomeError,
  startVideoFromSentence,
  type CatalogVideoType,
} from "../lib/catalog";

const SAMPLE_TYPES: CatalogVideoType[] = [
  {
    id: "shorts",
    name: "Short clip",
    description: "Phone-first clips: a few big words at a time, quick cuts.",
    templates: ["karaoke", "bold"],
    default_template: "karaoke",
  },
  {
    id: "explainer",
    name: "Explainer",
    description: "Calm narration with clear captions, for how-tos and lessons.",
    templates: ["calm", "minimal"],
    default_template: "calm",
  },
];

test("parseCatalogTypes keeps only real template-backed video types and drops fake or malformed entries", () => {
  const realTemplates = new Set(["bold", "minimal", "karaoke", "calm", "cinematic", "vintage-film", "vhs"]);
  const raw = [
    ...SAMPLE_TYPES,
    {
      id: "invented-type",
      name: "Invented",
      description: "Uses a template that does not exist.",
      templates: ["non-existent-template"],
      default_template: "non-existent-template",
    },
    { id: "", name: "Missing id", description: "bad", templates: ["bold"], default_template: "bold" },
    null,
    "not-an-object",
  ];

  const parsed = parseCatalogTypes(raw, realTemplates);
  expect(parsed).toEqual(SAMPLE_TYPES);
  expect(parseCatalogTypes(null, realTemplates)).toEqual([]);
  expect(parseCatalogTypes({}, realTemplates)).toEqual([]);
  expect(parseCatalogTypes([], realTemplates)).toEqual([]);
});

test("buildHomePrompt keeps a plain sentence or wraps a chosen video style in plain words", () => {
  expect(buildHomePrompt("  Why octopuses have three hearts  ", null)).toBe("Why octopuses have three hearts");
  const styled = buildHomePrompt("Why octopuses have three hearts", SAMPLE_TYPES[0]);
  expect(styled).toContain("Short clip");
  expect(styled).toContain("Why octopuses have three hearts");
  expect(hasForbiddenJargon(styled)).toBe(false);
});

test("startVideoFromSentence refuses empty text and starts the agent when available", async () => {
  const calls: { url: string; method: string; body: unknown }[] = [];
  const fakeFetch: typeof fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ url, method, body });
    if (url === "/api/agent/conversations" && method === "POST") {
      return new Response(JSON.stringify({ id: "6f1c2b3a-1111-4222-8333-444455556666" }), { status: 201 });
    }
    if (url === "/api/agent/conversations/6f1c2b3a-1111-4222-8333-444455556666/messages?wait=false" && method === "POST") {
      return new Response(JSON.stringify({ run: { id: "run-1", status: "running" }, reply: null }), { status: 202 });
    }
    return new Response(JSON.stringify({ error: "unexpected" }), { status: 500 });
  }) as typeof fetch;

  await expect(startVideoFromSentence("   ", null, fakeFetch)).resolves.toEqual({
    ok: false,
    error: "Write one sentence about the video you want to make, then press Make my video.",
  });
  expect(calls).toHaveLength(0);

  const started = await startVideoFromSentence("Why octopuses have three hearts", null, fakeFetch);
  expect(started).toEqual({
    ok: true,
    href: "/agent?c=6f1c2b3a-1111-4222-8333-444455556666",
    mode: "agent",
  });
  expect(calls).toEqual([
    {
      url: "/api/agent/conversations",
      method: "POST",
      body: { title: "Why octopuses have three hearts" },
    },
    {
      url: "/api/agent/conversations/6f1c2b3a-1111-4222-8333-444455556666/messages?wait=false",
      method: "POST",
      body: { text: "Why octopuses have three hearts" },
    },
  ]);
});

test("startVideoFromSentence falls back to the create flow when the agent is off", async () => {
  const calls: { url: string; method: string; body: unknown }[] = [];
  const fakeFetch: typeof fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ url, method, body });
    if (url === "/api/agent/conversations" && method === "POST") {
      return new Response(JSON.stringify({ detail: "The agent is off on this server." }), { status: 503 });
    }
    if (url === "/api/jobs" && method === "POST") {
      return new Response(JSON.stringify({ id: "11111111-2222-4333-8444-555555555555", status: "queued" }), {
        status: 201,
      });
    }
    return new Response(JSON.stringify({ error: "unexpected" }), { status: 500 });
  }) as typeof fetch;

  const started = await startVideoFromSentence("How bees make honey", SAMPLE_TYPES[1], fakeFetch);
  expect(started).toEqual({
    ok: true,
    href: "/jobs/11111111-2222-4333-8444-555555555555",
    mode: "create",
  });
  expect(calls[1]).toEqual({
    url: "/api/jobs",
    method: "POST",
    body: { topic: "How bees make honey", template: "calm" },
  });
});

test("plainHomeError always returns one plain sentence with the next step and no forbidden jargon", () => {
  for (const status of [400, 401, 403, 404, 422, 429, 500, 502, 503, null]) {
    const msg = plainHomeError(status, { detail: "tenant job render API key limit" });
    expect(hasForbiddenJargon(msg), `jargon found in: ${msg}`).toBe(false);
    expect(msg.length).toBeGreaterThan(15);
    expect(msg.endsWith(".")).toBe(true);
  }
});
