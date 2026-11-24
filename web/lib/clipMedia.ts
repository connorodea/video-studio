import { clipMediaTarget, isStudioId } from "./clips";

interface MediaDependencies {
  api: (path: string, init?: RequestInit) => Promise<Response>;
  fetchObject: (url: string, init: RequestInit) => Promise<Response>;
}

/** Stream only a tenant-authorized clip; object storage never receives the API credential. */
export async function serveClipMedia(req: Request, id: string, filename: string, deps: MediaDependencies): Promise<Response> {
  const failure = (error: string, status: number) => Response.json({ error }, { status, headers: { "Cache-Control": "no-store" } });
  if (!isStudioId(id) || !/^clip-[1-9]\d*\.mp4$/.test(filename)) return failure("Invalid clip.", 404);
  const range = req.headers.get("range");
  if (range && (!/^bytes=\d*-\d*$/.test(range) || range === "bytes=-")) return failure("Unsupported byte range.", 416);
  try {
    // Authorization happens for every playback/download request, including range requests.
    const listing = await deps.api(`/v1/jobs/${id}/files`, { signal: req.signal });
    if (!listing.ok) return new Response(await listing.text(), { status: listing.status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
    const metadata = await listing.json();
    const target = clipMediaTarget(metadata?.files, filename);
    if (!target) return failure("This clip is unavailable.", 404);
    const headers = new Headers();
    if (range) headers.set("Range", range);
    const init: RequestInit = { headers, signal: req.signal, redirect: "error", cache: "no-store" };
    // Only the configured API's signed-media endpoint receives the tenant bearer key.
    const media = target.kind === "api" ? await deps.api(target.path, init) : await deps.fetchObject(target.url, init);
    if (!media.ok) {
      await media.body?.cancel();
      return failure("The clip could not be loaded. Refresh downloads and try again.", media.status === 416 ? 416 : 502);
    }
    const responseHeaders = new Headers({
      "Content-Type": "video/mp4", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
      "Content-Disposition": `${new URL(req.url).searchParams.get("download") === "1" ? "attachment" : "inline"}; filename="${filename}"`,
    });
    for (const name of ["Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified"]) {
      const value = media.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    return new Response(media.body, { status: media.status, headers: responseHeaders });
  } catch {
    return failure("The clip service could not be reached. Try again.", 502);
  }
}
