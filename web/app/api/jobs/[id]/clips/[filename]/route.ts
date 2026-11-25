import { api } from "@/lib/api";
import { serveClipMedia } from "@/lib/clipMedia";

export const dynamic = "force-dynamic";

/** Same-origin playback keeps object-store URLs compatible with the restrictive media CSP. */
export async function GET(req: Request, ctx: { params: Promise<{ id: string; filename: string }> }): Promise<Response> {
  const { id, filename } = await ctx.params;
  return serveClipMedia(req, id, filename, { api, fetchObject: (url, init) => fetch(url, init) });
}
