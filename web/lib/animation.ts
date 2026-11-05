/** Long-form 16:9 animated videos (GET /v1/animation; POST /v1/jobs with kind "animated"). */
export type AnimationFormat = "short_reflection" | "long_listicle";

export type AnimationInfo = { enabled: boolean; reason: string | null; formats: AnimationFormat[] };

export const FORMAT_LABEL: Record<AnimationFormat, { name: string; note: string }> = {
  short_reflection: { name: "Short reflection", note: "One idea, a few minutes, calm narration." },
  long_listicle: { name: "Long listicle", note: "Numbered chapters, one point each." },
};

export function isAnimationFormat(v: unknown): v is AnimationFormat {
  return v === "short_reflection" || v === "long_listicle";
}

/** An unreadable answer counts as off: the tab then says why instead of offering a job the API refuses. */
export function parseAnimation(raw: unknown): AnimationInfo {
  if (typeof raw !== "object" || raw === null) return { enabled: false, reason: null, formats: [] };
  const r = raw as Record<string, unknown>;
  return {
    enabled: r.enabled === true,
    reason: typeof r.reason === "string" ? r.reason : null,
    formats: (Array.isArray(r.formats) ? r.formats : []).filter(isAnimationFormat),
  };
}
