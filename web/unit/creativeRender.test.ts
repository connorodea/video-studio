import { expect, test } from "@playwright/test";
import { creativeRenderClient, type CreativeBatchRequest } from "../lib/creativeRender";

test("keeps data text and idempotency keys across Studio render operations", async () => {
  const calls: { path: string; init?: RequestInit }[] = [];
  const client = creativeRenderClient(async (path, init) => {
    calls.push({ path, init });
    const status = init?.method === "POST" ? 202 : 200;
    return Response.json({ id: "receipt" }, { status });
  });
  const body: CreativeBatchRequest = {
    name: "Cards",
    render: { library_id: "library", reference: { design_id: "cards", revision: 1, sha256: "a".repeat(64) }, format: "mp4" },
    data_format: "json",
    data: '[{"value":0.00100}]',
  };
  await expect(client.submitBatch(body, "batch-key")).resolves.toEqual({ id: "receipt" });
  await client.submitRender(body.render, "render-key");
  await client.listBatches(5, "2026-12-04T00:00:00Z");
  await client.getBatch("receipt");
  await client.cancelBatch("receipt");

  expect(calls.map(({ path, init }) => [init?.method ?? "GET", path])).toEqual([
    ["POST", "/v1/creative/batches"],
    ["POST", "/v1/creative/renders"],
    ["GET", "/v1/creative/batches?limit=5&before=2026-12-04T00%3A00%3A00Z"],
    ["GET", "/v1/creative/batches/receipt"],
    ["POST", "/v1/creative/batches/receipt/cancel"],
  ]);
  expect(new Headers(calls[0].init?.headers).get("Idempotency-Key")).toBe("batch-key");
  expect(new Headers(calls[1].init?.headers).get("Idempotency-Key")).toBe("render-key");
  expect(JSON.parse(String(calls[0].init?.body))).toEqual(body);
});

test("returns an HTTP error when a batch is denied", async () => {
  const client = creativeRenderClient(async () => new Response(null, { status: 404 }));
  await expect(client.getBatch("foreign")).rejects.toThrow("HTTP 404");
});
