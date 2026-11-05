"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { FORMAT_LABEL, type AnimationFormat, type AnimationInfo } from "@/lib/animation";
import { apiError } from "./CreateForm";
import { useToast } from "./Toast";
import { Notice, button, input } from "./ui";

const MIN = 3;

/** A long-form 1920x1080 animated video: a topic and a format; the server's director writes, draws and narrates it. */
export function AnimatedForm({ info }: { info: AnimationInfo }) {
  const router = useRouter();
  const notify = useToast();
  const [topic, setTopic] = useState("");
  const [format, setFormat] = useState<AnimationFormat>(info.formats[0] ?? "short_reflection");
  const [minutes, setMinutes] = useState("");
  const [chapters, setChapters] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!info.enabled) {
    return (
      <Notice tone="info" title="Animated videos are off on this server">
        {info.reason ?? "The API did not say whether it can make animated videos. Refresh the page in a moment."}
      </Notice>
    );
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = topic.trim();
    if (trimmed.length < MIN) {
      setError(`Write at least ${MIN} characters so the director has something to work with.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "animated",
          topic: trimmed,
          animation_format: format,
          ...(minutes ? { minutes: Number(minutes) } : {}),
          ...(format === "long_listicle" && chapters ? { chapters: Number(chapters) } : {}),
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(apiError(res.status, body));
        return;
      }
      notify("Animated video queued. The director has started.", "success");
      if (typeof body.id === "string") router.push(`/jobs/${body.id}`);
      else router.refresh();
    } catch {
      setError("Could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} noValidate className="max-w-2xl space-y-6" data-testid="animated-form">
      <div className="space-y-2">
        <label htmlFor="animated-topic" className="block text-sm font-medium">
          What&apos;s your video about?
        </label>
        <textarea
          id="animated-topic"
          rows={3}
          maxLength={500}
          value={topic}
          onChange={(e) => setTopic(e.target.value)}
          placeholder="e.g. Why we keep small promises"
          className={input}
        />
        <p className="text-[13px] text-muted">
          A 16:9 animated video with narration and captions. It uses paid AI images, and takes longer than a short.
        </p>
      </div>

      <fieldset className="space-y-3">
        <legend className="text-sm font-medium">Format</legend>
        <div className="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Format">
          {info.formats.map((f) => (
            <label
              key={f}
              data-testid={`animated-format-${f}`}
              className={`cursor-pointer rounded-xl p-4 ring-1 ${format === f ? "bg-surface ring-2 ring-ring" : "ring-line"}`}
            >
              <input
                type="radio"
                name="animated-format"
                value={f}
                checked={format === f}
                onChange={() => setFormat(f)}
                className="sr-only"
              />
              <span className="block text-sm font-semibold">{FORMAT_LABEL[f].name}</span>
              <span className="mt-1 block text-[13px] text-muted">{FORMAT_LABEL[f].note}</span>
            </label>
          ))}
        </div>
      </fieldset>

      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-2">
          <label htmlFor="animated-minutes" className="block text-sm font-medium">
            Minutes <span className="font-normal text-muted">(optional)</span>
          </label>
          <input
            id="animated-minutes"
            type="number"
            min={1}
            max={180}
            step={0.5}
            value={minutes}
            onChange={(e) => setMinutes(e.target.value)}
            placeholder="format default"
            className={input}
          />
        </div>
        {format === "long_listicle" ? (
          <div className="space-y-2">
            <label htmlFor="animated-chapters" className="block text-sm font-medium">
              Chapters <span className="font-normal text-muted">(optional)</span>
            </label>
            <input
              id="animated-chapters"
              type="number"
              min={1}
              max={40}
              value={chapters}
              onChange={(e) => setChapters(e.target.value)}
              placeholder="format default"
              className={input}
            />
          </div>
        ) : null}
      </div>

      {error ? <Notice title="The video was not queued">{error}</Notice> : null}

      <button type="submit" disabled={busy} className={button.primary} data-testid="animated-submit">
        {busy ? "Queuing…" : "Make the animated video"}
      </button>
    </form>
  );
}
