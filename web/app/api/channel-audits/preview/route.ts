import { NextRequest, NextResponse } from "next/server";
import { api } from "@/lib/api";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest): Promise<NextResponse> {
  const data = await req.json().catch(() => null);
  if (!data || !Array.isArray(data.videos) || data.videos.length !== 1) {
    return NextResponse.json({ error: "Submit one video." }, { status: 400 });
  }
  const res = await api("/v1/channel-audits/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  return new NextResponse(await res.text(), {
    status: res.status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}
