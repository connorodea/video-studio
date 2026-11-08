"use client";

import { useState, type FormEvent } from "react";
import { button, card, input } from "./ui";

type Finding = { video_id: string; field: "title" | "description" | "tags" | "end_screen"; state: "present" | "missing" | "unknown" };
const labels: Record<Finding["field"], string> = { title: "Title", description: "Description", tags: "Tags", end_screen: "End screen" };
const states: Record<Finding["state"], string> = { present: "Present", missing: "Missing", unknown: "Unknown" };

export function ChannelAuditPreview() {
  const [videoId, setVideoId] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [findings, setFindings] = useState<Finding[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    setFindings(null);
    setError("");
    setBusy(true);
    try {
      const res = await fetch("/api/channel-audits/preview", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ videos: [{ video_id: videoId, title: title.trim() ? title : null, description: description.trim() ? description : null }] }),
      });
      if (!res.ok) throw new Error("Could not review this video. Check the video ID and try again.");
      setFindings(await res.json() as Finding[]);
    } catch {
      setError("Could not review this video. Check the video ID and try again.");
    } finally { setBusy(false); }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <form onSubmit={submit} className={`${card} space-y-4 p-6`}>
        <h2 className="text-xl font-semibold">Video details</h2>
        <label className="block space-y-1 text-sm"><span>Video ID</span><input className={input} required minLength={11} maxLength={11} pattern="[A-Za-z0-9_-]{11}" value={videoId} onChange={e => setVideoId(e.target.value)} /></label>
        <label className="block space-y-1 text-sm"><span>Title</span><input className={input} maxLength={500} value={title} onChange={e => setTitle(e.target.value)} /></label>
        <label className="block space-y-1 text-sm"><span>Description</span><textarea className={input} maxLength={5000} rows={5} value={description} onChange={e => setDescription(e.target.value)} /></label>
        <button className={button.primary} disabled={busy}>{busy ? "Reviewing…" : "Review details"}</button>
        {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
      </form>
      <section className={`${card} p-6`} aria-labelledby="audit-results">
        <h2 id="audit-results" className="text-xl font-semibold">Review</h2>
        {findings ? <ul className="mt-4 divide-y divide-line" aria-live="polite">{findings.map(f => <li key={f.field} className="flex justify-between gap-3 py-3"><span>{labels[f.field]}</span><span className="text-muted">{states[f.state]}</span></li>)}</ul> : <p className="mt-3 text-sm text-muted">Results appear here after review.</p>}
      </section>
    </div>
  );
}
