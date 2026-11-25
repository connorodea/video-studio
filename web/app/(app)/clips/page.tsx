import { getAccount, getCaptionStyles } from "@/lib/server";
import { DEFAULT_CLIP_SETTINGS, readClipCheckpoint, type ClipCheckpoint } from "@/lib/clips";
import { ClipWorkspace } from "../../components/ClipWorkspace";

export const dynamic = "force-dynamic";

export default async function ClipsPage({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const [account, styles, raw] = await Promise.all([getAccount(), getCaptionStyles(), searchParams]);
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(raw)) {
    if (typeof value === "string") query.set(key, value);
    else if (Array.isArray(value)) query.set(key, "invalid-duplicate-value");
  }
  let initial: ClipCheckpoint = { settings: { ...DEFAULT_CLIP_SETTINGS } };
  let initialError: string | null = null;
  try { initial = readClipCheckpoint(query); }
  catch (error) { initialError = error instanceof Error ? error.message : "This clipping link is invalid."; }
  return <ClipWorkspace key={query.toString()} initial={initial} initialError={initialError} account={account} styles={styles} />;
}
