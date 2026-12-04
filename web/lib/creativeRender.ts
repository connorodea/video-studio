type StudioTransport = (path: string, init?: RequestInit) => Promise<Response>;

export type CreativeRenderRequest = {
  library_id: string;
  reference: { design_id: string; revision: number; sha256: string };
  format: "png" | "jpeg" | "mp4";
  frame?: number | null;
  transparent?: boolean;
  values?: {
    canvas?: { width: number; height: number } | null;
    overrides?: { kind: "text" | "color" | "image" | "geometry" | "font"; name: string; value: unknown }[];
  };
  audio?: { asset_id: string; asset_sha256: string; start_frame?: number; end_frame: number; gain_db?: number }[];
};

export type CreativeBatchRequest = {
  name: string;
  render: CreativeRenderRequest;
  data_format: "csv" | "json";
  data: string;
  bindings?: string[];
  webhook_url?: string | null;
};

type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type CreativeJob = {
  id: string;
  status: JobStatus;
  progress: number;
  error: string | null;
  result: { file: string; sha256: string; width: number; height: number; duration_ms: number; size_bytes: number } | null;
};

export type CreativeBatchSummary = { id: string; name: string; created_at: string; row_count: number };

export type CreativeBatch = CreativeBatchSummary & {
  status: "queued" | "running" | "completed";
  counts: Record<JobStatus | "rejected", number>;
  rows: { row: number; status: JobStatus | "rejected"; error: string | null; job: CreativeJob | null }[];
};

const batches = "/v1/creative/batches";

/** Uses the caller's authenticated Studio transport. The server validates requests and owns retries. */
export function creativeRenderClient(request: StudioTransport) {
  async function read<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await request(path, init);
    if (!response.ok) {
      throw new Error(`Studio request failed with HTTP ${response.status}`);
    }
    return response.json() as Promise<T>;
  }

  function submit<T>(path: string, body: CreativeRenderRequest | CreativeBatchRequest, idempotencyKey: string) {
    return read<T>(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(body),
    });
  }

  return {
    submitRender(body: CreativeRenderRequest, idempotencyKey: string) {
      return submit<CreativeJob>("/v1/creative/renders", body, idempotencyKey);
    },
    submitBatch(body: CreativeBatchRequest, idempotencyKey: string) {
      return submit<CreativeBatch>(batches, body, idempotencyKey);
    },
    listBatches(limit = 20, before?: string) {
      const params = new URLSearchParams({ limit: String(limit) });
      if (before !== undefined) params.set("before", before);
      return read<CreativeBatchSummary[]>(`${batches}?${params}`);
    },
    getBatch(batchId: string) {
      return read<CreativeBatch>(`${batches}/${encodeURIComponent(batchId)}`);
    },
    cancelBatch(batchId: string) {
      return read<CreativeBatch>(`${batches}/${encodeURIComponent(batchId)}/cancel`, { method: "POST" });
    },
  };
}
