import { NextRequest, NextResponse } from "next/server";
import { KEY_COOKIE, SESSION_COOKIE, apiUrl, extractSessionCookie } from "@/lib/api";

export const dynamic = "force-dynamic";

function detailMessage(body: unknown, fallback: string): string {
  if (body && typeof body === "object") {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail[0] && typeof detail[0] === "object" && "msg" in detail[0]) {
      return String((detail[0] as { msg: unknown }).msg);
    }
  }
  return fallback;
}

export async function POST(req: NextRequest): Promise<NextResponse> {
  const payload = await req.json().catch(() => null);
  const email = typeof payload?.email === "string" ? payload.email.trim() : "";
  const password = typeof payload?.password === "string" ? payload.password : "";
  const name = typeof payload?.name === "string" && payload.name.trim() ? payload.name.trim() : undefined;

  if (!email || !password) {
    return NextResponse.json({ error: "email and password are required" }, { status: 400 });
  }

  const upstream = await fetch(apiUrl("/v1/auth/signup"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password, ...(name ? { name } : {}) }),
    cache: "no-store",
  }).catch(() => null);

  if (!upstream) return NextResponse.json({ error: "API unreachable" }, { status: 502 });
  const body = await upstream.json().catch(() => ({}));
  if (!upstream.ok) {
    return NextResponse.json(
      { error: detailMessage(body, `signup failed (${upstream.status})`) },
      { status: upstream.status },
    );
  }

  const res = NextResponse.json({ ok: true, ...body }, { status: upstream.status });
  const sessionToken = extractSessionCookie(upstream);
  if (sessionToken) {
    res.cookies.set(SESSION_COOKIE, sessionToken, {
      httpOnly: true,
      sameSite: "lax",
      secure: process.env.NODE_ENV === "production",
      path: "/",
      maxAge: 60 * 60 * 24 * 7,
    });
  }
  res.cookies.delete(KEY_COOKIE);
  return res;
}
