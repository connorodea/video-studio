import { expect, test } from "@playwright/test";
import { serveClipMedia } from "../lib/clipMedia";

const id = "12345678-1234-1234-1234-123456789abc";
const url = `https://studio.example/api/jobs/${id}/clips/clip-1.mp4`;
const forbiddenObjectFetch = async (): Promise<Response> => { throw new Error("Object storage must not be contacted"); };

test("unauthorized or foreign-tenant clip requests never reach storage", async () => {
  for (const status of [401, 404]) {
    const paths: string[] = [];
    const result = await serveClipMedia(new Request(url), id, "clip-1.mp4", {
      api: async (path) => { paths.push(path); return Response.json({ detail: "unavailable" }, { status }); },
      fetchObject: forbiddenObjectFetch,
    });
    expect(result.status).toBe(status);
    expect(paths).toEqual([`/v1/jobs/${id}/files`]);
    expect(await result.json()).toEqual({ detail: "unavailable" });
  }
});

test("an allowed object clip streams byte ranges with no bearer and no redirects", async () => {
  const controller = new AbortController();
  const req = new Request(`${url}?download=1`, { headers: { Range: "bytes=4-7", Authorization: "Bearer browser-must-not-forward" }, signal: controller.signal });
  let bodyRead = false;
  const body = new ReadableStream<Uint8Array>({ start(stream) { stream.enqueue(new Uint8Array([4, 5, 6, 7])); stream.close(); } });
  const media = new Response(body, { status: 206, headers: { "Content-Length": "4", "Content-Range": "bytes 4-7/100", "Accept-Ranges": "bytes", "Set-Cookie": "never=forward", Location: "https://unexpected.example" } });
  media.arrayBuffer = async () => { bodyRead = true; throw new Error("Do not buffer media"); };
  const result = await serveClipMedia(req, id, "clip-1.mp4", {
    api: async (path, init) => {
      expect(path).toBe(`/v1/jobs/${id}/files`);
      expect(init?.signal).toBe(req.signal);
      return Response.json({ files: { "clip-1.mp4": "https://bucket.example/video.mp4?signature=secret" } });
    },
    fetchObject: async (target, init) => {
      expect(target).toBe("https://bucket.example/video.mp4?signature=secret");
      expect(new Headers(init.headers).get("Authorization")).toBeNull();
      expect(new Headers(init.headers).get("Range")).toBe("bytes=4-7");
      expect(init.redirect).toBe("error");
      expect(init.signal).toBe(req.signal);
      return media;
    },
  });
  expect(result.status).toBe(206);
  expect(result.headers.get("Content-Range")).toBe("bytes 4-7/100");
  expect(result.headers.get("Content-Length")).toBe("4");
  expect(result.headers.get("Content-Disposition")).toBe('attachment; filename="clip-1.mp4"');
  expect(result.headers.get("Set-Cookie")).toBeNull();
  expect(result.headers.get("Location")).toBeNull();
  expect(bodyRead).toBe(false);
  expect(Array.from(new Uint8Array(await result.arrayBuffer()))).toEqual([4, 5, 6, 7]);
});

test("local signed clips use only the API path after tenant authorization", async () => {
  const calls: string[] = [];
  const response = await serveClipMedia(new Request(url, { headers: { Range: "bytes=0-" } }), id, "clip-1.mp4", {
    api: async (path, init) => {
      calls.push(path);
      if (calls.length === 1) return Response.json({ files: { "clip-1.mp4": "http://api:8080/v1/media/signed.token" } });
      expect(path).toBe("/v1/media/signed.token");
      expect(new Headers(init?.headers).get("Range")).toBe("bytes=0-");
      expect(init?.redirect).toBe("error");
      return new Response(new Uint8Array([1, 2, 3]));
    },
    fetchObject: forbiddenObjectFetch,
  });
  expect(response.status).toBe(200);
  expect(calls).toEqual([`/v1/jobs/${id}/files`, "/v1/media/signed.token"]);
});

test("invalid identifiers and ranges are rejected before accessing tenant data", async () => {
  let calls = 0;
  const deps = { api: async () => { calls += 1; return Response.json({}); }, fetchObject: forbiddenObjectFetch };
  expect((await serveClipMedia(new Request(url), "../keys", "clip-1.mp4", deps)).status).toBe(404);
  expect((await serveClipMedia(new Request(url), id, "../metadata.json", deps)).status).toBe(404);
  expect((await serveClipMedia(new Request(url, { headers: { Range: "bytes=0-1,4-5" } }), id, "clip-1.mp4", deps)).status).toBe(416);
  expect(calls).toBe(0);
});

test("missing clips and invalid upstream targets cannot trigger object requests", async () => {
  for (const files of [{}, { "clip-1.mp4": "http://169.254.169.254/latest/meta-data" }]) {
    const response = await serveClipMedia(new Request(url), id, "clip-1.mp4", {
      api: async () => Response.json({ files }), fetchObject: forbiddenObjectFetch,
    });
    expect(response.status).toBe(404);
  }
});
