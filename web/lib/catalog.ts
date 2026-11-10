import { titleFrom } from "./agent";

export interface CatalogVideoType {
  id: string;
  name: string;
  description: string;
  templates: string[];
  default_template: string;
}

const SLUG = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

// Built-in template ids from video_studio.templates so fake or unknown templates are dropped even when /v1/templates is not passed.
export const BUILTIN_TEMPLATE_IDS = new Set([
  "bold",
  "minimal",
  "karaoke",
  "calm",
  "cinematic",
  "vintage-film",
  "vhs",
  "explainer",
]);

const FORBIDDEN_JARGON = /\b(job|jobs|render|renders|rendering|rendered|tenant|tenants|api key|api keys)\b/i;

export function hasForbiddenJargon(text: string): boolean {
  return FORBIDDEN_JARGON.test(text);
}

/**
 * Validates the /v1/catalog/types payload. Only video types backed by real templates are kept;
 * malformed entries or types naming missing templates are dropped, and sample videos are never faked.
 */
export function parseCatalogTypes(raw: unknown, realTemplateIds?: Iterable<string>): CatalogVideoType[] {
  if (!Array.isArray(raw)) return [];
  const allowed = realTemplateIds ? new Set(realTemplateIds) : BUILTIN_TEMPLATE_IDS;
  if (allowed.size === 0) return [];
  const list: CatalogVideoType[] = [];
  for (const row of raw) {
    if (typeof row !== "object" || row === null) continue;
    const { id, name, description, templates, default_template } = row as Record<string, unknown>;
    if (typeof id !== "string" || !SLUG.test(id)) continue;
    if (typeof name !== "string" || !name.trim()) continue;
    if (typeof description !== "string" || !description.trim()) continue;
    if (!Array.isArray(templates) || templates.length === 0) continue;
    const validTemplates = templates.filter((t): t is string => typeof t === "string" && SLUG.test(t));
    if (validTemplates.length !== templates.length) continue;
    if (!validTemplates.every((t) => allowed.has(t))) continue;
    const def =
      typeof default_template === "string" && validTemplates.includes(default_template)
        ? default_template
        : validTemplates[0];
    list.push({
      id,
      name: name.trim(),
      description: description.trim(),
      templates: validTemplates,
      default_template: def,
    });
  }
  return list;
}

/** Plain-word prompt sent to the agent when the user types a sentence (and optionally picks a style). */
export function buildHomePrompt(sentence: string, selectedType: CatalogVideoType | null): string {
  const clean = sentence.trim();
  if (!clean) return "";
  if (!selectedType) return clean;
  return `Make a video in the ${selectedType.name} style about ${clean}. ${selectedType.description} Keep the captions short and plain.`;
}

/** One plain sentence with the next step, free of internal jargon (Grandparent test). */
export function plainHomeError(status: number | null, raw?: unknown): string {
  void raw;
  if (status === 400 || status === 422) {
    return "Please write a slightly longer sentence about your video idea, then press Make my video.";
  }
  if (status === 401 || status === 403) {
    return "Please sign in again, then press Make my video.";
  }
  if (status === 429) {
    return "You already have videos being made right now, so wait a minute and press Make my video again.";
  }
  if (status === 503) {
    return "The video maker is busy right now, so wait a minute and press Make my video again.";
  }
  return "We could not start your video right now, so check your connection and press Make my video again.";
}

export type StartVideoResult =
  | { ok: true; href: string; mode: "agent" | "create" }
  | { ok: false; error: string };

/**
 * Starts the agent with the user's sentence (POST /api/agent/conversations -> POST .../messages?wait=false).
 * When the conversational agent is off on this server (503/404 on conversation creation), falls back to
 * the existing create flow (POST /api/jobs) so one sentence always starts a video.
 */
export async function startVideoFromSentence(
  sentence: string,
  selectedType: CatalogVideoType | null,
  fetchFn: typeof fetch = fetch,
): Promise<StartVideoResult> {
  const clean = sentence.trim();
  if (!clean) {
    return {
      ok: false,
      error: "Write one sentence about the video you want to make, then press Make my video.",
    };
  }
  const prompt = buildHomePrompt(clean, selectedType);
  try {
    const convRes = await fetchFn("/api/agent/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: titleFrom(clean) }),
    });
    if (convRes.ok) {
      const conv = (await convRes.json().catch(() => null)) as { id?: unknown } | null;
      if (typeof conv?.id === "string" && conv.id) {
        const msgRes = await fetchFn(`/api/agent/conversations/${conv.id}/messages?wait=false`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: prompt }),
        });
        if (msgRes.ok) {
          return { ok: true, href: `/agent?c=${conv.id}`, mode: "agent" };
        }
        const msgBody = await msgRes.json().catch(() => null);
        return { ok: false, error: plainHomeError(msgRes.status, msgBody) };
      }
    }
    if (convRes.status !== 503 && convRes.status !== 404) {
      const body = await convRes.json().catch(() => null);
      return { ok: false, error: plainHomeError(convRes.status, body) };
    }
    // Agent is off on this server: use the create flow so the sentence still makes the video.
    const topic = clean.length < 3 ? `${clean} video` : clean.slice(0, 500);
    const jobRes = await fetchFn("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        topic,
        template: selectedType?.default_template ?? "bold",
      }),
    });
    const jobBody = (await jobRes.json().catch(() => null)) as { id?: unknown } | null;
    if (!jobRes.ok || typeof jobBody?.id !== "string" || !jobBody.id) {
      return { ok: false, error: plainHomeError(jobRes.status, jobBody) };
    }
    return { ok: true, href: `/jobs/${jobBody.id}`, mode: "create" };
  } catch {
    return { ok: false, error: plainHomeError(null) };
  }
}
