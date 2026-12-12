import { cookies } from "next/headers";

const API_URL = process.env.VS_API_URL ?? "http://localhost:8080";

export const KEY_COOKIE = "vs_key";
export const SESSION_COOKIE = "vs_session";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Job ids are interpolated into API paths, so only canonical UUIDs are accepted. */
export function isJobId(id: string): boolean {
  return UUID.test(id);
}

/** Build upstream auth headers from whichever credential cookie is present. */
export function applyAuthHeaders(
  headers: Headers,
  key: string | undefined,
  session: string | undefined,
): void {
  if (key) {
    headers.set("Authorization", `Bearer ${key}`);
  } else if (session) {
    headers.set("Cookie", `${SESSION_COOKIE}=${session}`);
  }
}

/** Extract the raw `vs_session` value from an upstream FastAPI Set-Cookie header. */
export function extractSessionCookie(res: Response): string | null {
  const raw = res.headers.get("set-cookie");
  if (!raw) return null;
  const match = /(?:^|,\s*)vs_session=([^;,\s]+)/.exec(raw);
  return match ? match[1] : null;
}

/** Forward a request to the Python API with the bearer key or session cookie. */
export async function api(path: string, init?: RequestInit): Promise<Response> {
  const jar = await cookies();
  const key = jar.get(KEY_COOKIE)?.value;
  const session = jar.get(SESSION_COOKIE)?.value;
  const headers = new Headers(init?.headers);
  applyAuthHeaders(headers, key, session);
  return fetch(`${API_URL}${path}`, { ...init, headers, cache: "no-store" });
}

export function apiUrl(path: string): string {
  return `${API_URL}${path}`;
}
