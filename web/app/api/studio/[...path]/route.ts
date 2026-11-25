import { NextRequest, NextResponse } from "next/server";
import { api } from "@/lib/api";
import { isClippingAttemptKey, isStudioId, studioProxyPath, validateClipSettings, type ClipSettings } from "@/lib/clips";

export const dynamic = "force-dynamic";
type Context = { params: Promise<{ path: string[] }> };

async function forward(req: NextRequest, ctx: Context): Promise<NextResponse> {
  const { path } = await ctx.params;
  const upstream = studioProxyPath(req.method, path, req.nextUrl.searchParams);
  if (!upstream) return NextResponse.json({ error: "Unknown Studio route." }, { status: 404 });
  const headers = new Headers({ "Content-Type": "application/json" });
  let body: string | undefined;
  if (req.method === "POST") {
    if (req.headers.get("sec-fetch-site") === "cross-site") {
      return NextResponse.json({ error: "Cross-site requests are not allowed." }, { status: 403 });
    }
    if (!req.headers.get("content-type")?.toLowerCase().startsWith("application/json")) {
      return NextResponse.json({ error: "Send a JSON request." }, { status: 415 });
    }
    const raw = await req.text();
    if (raw.length > 8192) return NextResponse.json({ error: "Request is too large." }, { status: 413 });
    let value: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("shape");
      value = parsed as Record<string, unknown>;
    } catch {
      return NextResponse.json({ error: "Invalid JSON request." }, { status: 400 });
    }
    const key = req.headers.get("idempotency-key");
    if (path[0] === "clip-workflows") {
      // Cancel is idempotent on the native workflow ID, not a new admission.
      if (Object.keys(value).length) return NextResponse.json({ error: "Cancellation takes no options." }, { status: 400 });
      body = "{}";
    } else {
      const stage = path.length === 1 ? "create" : path[2] === "transcribe" ? "transcribe" : path[2] === "clip-workflows" ? "workflow" : "render";
      if (!isClippingAttemptKey(key, stage)) {
        return NextResponse.json({ error: "A valid clipping attempt key is required." }, { status: 400 });
      }
      headers.set("Idempotency-Key", key);
      if (path.length === 1) {
        if (!isStudioId(value.upload_id) || typeof value.name !== "string" || !value.name.trim() || value.name.length > 200) {
          return NextResponse.json({ error: "A valid upload and project name are required." }, { status: 400 });
        }
        body = JSON.stringify({ upload_id: value.upload_id, name: value.name.trim() });
      } else if (path[2] === "transcribe") {
        body = "{}";
      } else {
        const settings: ClipSettings = {
          count: value.count as number,
          min_seconds: value.min_seconds as number,
          max_seconds: value.max_seconds as number,
          caption_style: value.caption_style as string | null,
        };
        const error = validateClipSettings(settings);
        if (error) return NextResponse.json({ error }, { status: 400 });
        body = JSON.stringify(settings);
      }
    }
  }
  try {
    const res = await api(upstream, { method: req.method, headers, body, signal: req.signal });
    const responseHeaders = new Headers({ "Content-Type": "application/json", "Cache-Control": "no-store" });
    for (const name of ["Retry-After", "Idempotency-Replayed"]) {
      const value = res.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    return new NextResponse(await res.text(), { status: res.status, headers: responseHeaders });
  } catch {
    return NextResponse.json({ error: "The video API could not be reached. Retry to recover this attempt." }, { status: 502 });
  }
}

export const GET = forward;
export const POST = forward;
