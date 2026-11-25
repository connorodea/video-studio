import { NextRequest, NextResponse } from "next/server";
import { apiUrl, isJobId } from "@/lib/api";
import { billingReturnStatus } from "@/lib/billing";
import { publicUrl } from "@/lib/publicUrl";

const PUBLIC = ["/billing-return", "/login", "/logout", "/api/auth", "/help", "/icon.svg", "/caption-styles", "/llms.txt"];

const JOB_PAGE = /^\/jobs\/([^/]+)$/;

/**
 * The (app) loading.tsx files flush the response before the page runs, so notFound() in the page
 * can only change the text, never the status. Answer the first load of an unknown job here.
 * Client-side navigation (rsc header) is left alone: it has no status to get right.
 */
async function missingJob(req: NextRequest, key: string): Promise<boolean> {
  const match = JOB_PAGE.exec(req.nextUrl.pathname);
  if (!match || req.method !== "GET" || req.headers.has("rsc")) return false;
  if (!isJobId(match[1])) return true;
  try {
    const res = await fetch(apiUrl(`/v1/jobs/${match[1]}`), {
      headers: { Authorization: `Bearer ${key}` },
      cache: "no-store",
    });
    return res.status === 404;
  } catch {
    return false; // API down: let the page show its own error.
  }
}

export async function proxy(req: NextRequest): Promise<NextResponse> {
  const { pathname } = req.nextUrl;
  const billing = pathname === "/" && req.method === "GET" ? billingReturnStatus(req.nextUrl.searchParams) : null;
  if (billing) {
    const destination = req.nextUrl.clone();
    destination.pathname = "/billing-return";
    destination.search = `?billing=${billing}`;
    return NextResponse.rewrite(destination);
  }
  if (PUBLIC.some((p) => pathname === p || pathname.startsWith(`${p}/`))) return NextResponse.next();
  const key = req.cookies.get("vs_key")?.value;
  if (!key) {
    if (pathname.startsWith("/api/billing/")) {
      return NextResponse.json({ error: "Your session expired. Log in again and retry." }, { status: 401, headers: { "Cache-Control": "no-store" } });
    }
    return NextResponse.redirect(publicUrl(req, "/login"));
  }
  if (await missingJob(req, key)) {
    const missing = req.nextUrl.clone();
    missing.pathname = "/jobs/missing";
    return NextResponse.rewrite(missing, { status: 404 });
  }
  return NextResponse.next();
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
