import { NextRequest, NextResponse } from "next/server";
import { KEY_COOKIE, SESSION_COOKIE, apiUrl, extractSessionCookie } from "@/lib/api";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest): Promise<NextResponse> {
  const payload = await req.json().catch(() => null);
  const email = typeof payload?.email === "string" ? payload.email.trim() : "";
  const password = typeof payload?.password === "string" ? payload.password : "";
  if (!email || !password) {
    return NextResponse.json({ error: "email and password are required" }, { status: 400 });
  }

  const upstream = await fetch(apiUrl("/v1/auth/login"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
    cache: "no-store",
  }).catch(() => null);

  if (!upstream) return NextResponse.json({ error: "API unreachable" }, { status: 502 });
  const body = (await upstream.json().catch(() => ({}))) as Record<string, unknown>;
  if (!upstream.ok) {
    const msg = typeof body.detail === "string" ? body.detail : "invalid email or password";
    return NextResponse.json({ error: msg }, { status: upstream.status });
  }

  const res = NextResponse.json({ ok: true, ...body });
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
