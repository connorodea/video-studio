"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import {
  type CatalogVideoType,
  parseCatalogTypes,
  startVideoFromSentence,
} from "@/lib/catalog";
import { scene, type Template } from "@/lib/templates";
import { Icon } from "./Icon";

interface SpeechRecognitionAlternativeLike {
  transcript?: string;
}

interface SpeechRecognitionResultLike {
  0?: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionEventLike {
  results?: ArrayLike<SpeechRecognitionResultLike>;
}

interface SpeechRecognitionInstance {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionInstance;

export function HomeHero({
  initialTypes,
  templates,
}: {
  initialTypes: CatalogVideoType[];
  templates: Template[];
}) {
  const router = useRouter();
  const promptRef = useRef<HTMLTextAreaElement | null>(null);
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);

  const [prompt, setPrompt] = useState("");
  const [types, setTypes] = useState<CatalogVideoType[]>(initialTypes);
  const [selectedTypeId, setSelectedTypeId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    promptRef.current?.focus();
  }, []);

  useEffect(() => {
    let cancelled = false;
    const allowedIds = templates.length > 0 ? templates.map((t) => t.id) : undefined;
    fetch("/api/catalog/types", { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) return;
        const data: unknown = await res.json().catch(() => null);
        if (cancelled || !Array.isArray(data)) return;
        setTypes(parseCatalogTypes(data, allowedIds));
      })
      .catch(() => {
        /* Keep server-fetched types when offline. */
      });
    return () => {
      cancelled = true;
    };
  }, [templates]);

  const selectedType = types.find((t) => t.id === selectedTypeId) ?? null;
  const trimmedPrompt = prompt.trim();
  const canSubmit = trimmedPrompt.length > 0 && !busy;

  function toggleMicrophone() {
    setError(null);
    if (listening && recognitionRef.current) {
      recognitionRef.current.stop();
      setListening(false);
      promptRef.current?.focus();
      return;
    }

    const win = typeof window !== "undefined" ? (window as unknown as Record<string, unknown>) : {};
    const Ctor = (win.SpeechRecognition ?? win.webkitSpeechRecognition) as SpeechRecognitionCtor | undefined;
    if (!Ctor) {
      setStatusMessage(
        "Voice typing is not available in this browser, so type one sentence in the box above and press Make my video.",
      );
      promptRef.current?.focus();
      return;
    }

    try {
      const recognition = new Ctor();
      recognition.lang = "en-US";
      recognition.interimResults = false;
      recognition.maxAlternatives = 1;
      recognition.onresult = (event) => {
        const spoken = event.results?.[0]?.[0]?.transcript?.trim() ?? "";
        if (spoken) {
          setPrompt((prev) => (prev.trim() ? `${prev.trim()} ${spoken}` : spoken));
        }
      };
      recognition.onerror = () => {
        setListening(false);
        setStatusMessage("We could not hear that clearly, so try speaking again or type your sentence above.");
      };
      recognition.onend = () => {
        setListening(false);
        promptRef.current?.focus();
      };
      recognitionRef.current = recognition;
      setStatusMessage("Listening now — speak one sentence about the video you want to make.");
      setListening(true);
      recognition.start();
    } catch {
      setListening(false);
      setStatusMessage(
        "Voice typing could not start, so type one sentence in the box above and press Make my video.",
      );
      promptRef.current?.focus();
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!canSubmit) return;
    setBusy(true);
    setError(null);
    setStatusMessage("Starting your video now — we are opening your video workspace.");
    const result = await startVideoFromSentence(prompt, selectedType);
    if (!result.ok) {
      setBusy(false);
      setStatusMessage(null);
      setError(result.error);
      promptRef.current?.focus();
      return;
    }
    router.push(result.href);
  }

  function handleSelectType(typeId: string) {
    setSelectedTypeId((prev) => (prev === typeId ? null : typeId));
    promptRef.current?.focus();
  }

  return (
    <div className="space-y-10 pb-16 text-lg">
      {/* Minimax-style dark centred hero with one big prompt box */}
      <section
        aria-label="Make a video from one sentence"
        className="relative overflow-hidden rounded-[2rem] border border-white/15 bg-[#07090f] px-5 py-10 text-[#f5f7fb] shadow-2xl sm:px-10 sm:py-16"
      >
        <div
          aria-hidden
          className="pointer-events-none absolute left-1/2 top-0 h-80 w-[42rem] -translate-x-1/2 rounded-full bg-[radial-gradient(circle,rgba(230,80,43,0.28)_0%,rgba(93,143,138,0.12)_45%,transparent_75%)] blur-3xl"
        />

        <div className="relative mx-auto max-w-3xl text-center">
          <p className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/5 px-4 py-1.5 text-lg font-medium text-[#d5dced]">
            <Icon name="spark" className="size-5 text-[#ff7857]" />
            <span>One sentence makes a finished vertical video</span>
          </p>

          <h1 className="mt-5 font-display text-3xl font-bold tracking-tight text-white sm:text-5xl lg:text-6xl">
            What should your video be about?
          </h1>

          <p className="mx-auto mt-4 max-w-2xl text-lg leading-relaxed text-[#c6d0e3] sm:text-xl">
            Write one plain sentence below and press{" "}
            <span className="font-semibold text-white">Make my video</span>. We write the script, record the voice, add
            captions, and prepare your video to watch, download, or share.
          </p>

          <form onSubmit={handleSubmit} className="mt-8 text-left">
            <div className="rounded-3xl border border-white/20 bg-[#101420]/95 p-4 shadow-xl transition focus-within:border-[#ff7857] focus-within:ring-2 focus-within:ring-[#ff7857]/40 sm:p-6">
              <label htmlFor="home-prompt" className="block text-lg font-medium text-[#d5dced]">
                Describe your video in one sentence
                {selectedType ? (
                  <span className="ml-2 inline-flex items-center rounded-full bg-white/10 px-3 py-0.5 text-lg font-semibold text-white">
                    Style: {selectedType.name}
                  </span>
                ) : null}
              </label>

              <textarea
                ref={promptRef}
                id="home-prompt"
                data-testid="home-prompt"
                rows={3}
                value={prompt}
                onChange={(e) => {
                  setPrompt(e.target.value);
                  if (error) setError(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    if (canSubmit) {
                      void handleSubmit(e);
                    }
                  }
                }}
                placeholder="For example: Why octopuses have three hearts and blue blood."
                className="mt-3 w-full resize-none bg-transparent text-lg leading-relaxed text-white placeholder:text-[#8d98b0] focus:outline-none sm:text-xl"
              />

              <div className="mt-4 flex flex-col gap-3 border-t border-white/10 pt-4 sm:flex-row sm:items-center sm:justify-between">
                <button
                  type="button"
                  data-testid="home-mic"
                  onClick={toggleMicrophone}
                  aria-pressed={listening}
                  aria-label={listening ? "Stop voice input" : "Speak your video idea"}
                  className={`inline-flex min-h-14 min-w-14 items-center justify-center gap-2.5 rounded-2xl border px-5 py-3 text-lg font-medium transition ${
                    listening
                      ? "border-[#ff7857] bg-[#ff7857]/20 text-white"
                      : "border-white/20 bg-white/5 text-[#e4e9f5] hover:border-white/35 hover:bg-white/10"
                  }`}
                >
                  <Icon name="mic" className="size-5" />
                  <span>{listening ? "Stop listening" : "Use microphone"}</span>
                </button>

                <button
                  type="submit"
                  disabled={!canSubmit}
                  className="inline-flex min-h-14 w-full items-center justify-center gap-3 rounded-2xl bg-[#e6502b] px-8 py-3.5 text-lg font-semibold text-white shadow-lg transition hover:bg-[#ff6440] disabled:cursor-not-allowed disabled:bg-white/15 disabled:text-white/45 sm:w-auto sm:text-xl"
                >
                  <Icon name="spark" className="size-5" />
                  <span>{busy ? "Starting your video…" : "Make my video"}</span>
                </button>
              </div>
            </div>
          </form>

          {error ? (
            <div
              role="alert"
              className="mt-5 rounded-2xl border border-[#ff7857]/50 bg-[#2a1210] px-5 py-4 text-left text-lg leading-relaxed text-[#ffd7ce]"
            >
              {error}
            </div>
          ) : null}

          {statusMessage && !error ? (
            <p
              aria-live="polite"
              className="mt-5 rounded-2xl border border-white/15 bg-white/5 px-5 py-3.5 text-left text-lg leading-relaxed text-[#dce3f3]"
            >
              {statusMessage}
            </p>
          ) : null}
        </div>
      </section>

      {/* Gemflix-style gallery row of real video types from /v1/catalog/types */}
      <section
        aria-labelledby="video-types-heading"
        data-testid="catalog-types-gallery"
        className="rounded-[2rem] border border-white/15 bg-[#0a0d16] p-5 text-[#f5f7fb] shadow-xl sm:p-8"
      >
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 id="video-types-heading" className="font-display text-2xl font-bold tracking-tight text-white sm:text-3xl">
              Video styles
            </h2>
            <p className="mt-1 text-lg leading-relaxed text-[#c2cce0]">
              Tap a style below to use that look, or leave it automatic and press Make my video.
            </p>
          </div>
          {selectedType ? (
            <button
              type="button"
              onClick={() => {
                setSelectedTypeId(null);
                promptRef.current?.focus();
              }}
              className="inline-flex min-h-12 items-center self-start rounded-xl border border-white/20 bg-white/5 px-4 py-2 text-lg font-medium text-white hover:bg-white/10 sm:self-auto"
            >
              Use automatic style
            </button>
          ) : null}
        </div>

        {types.length === 0 ? (
          <div
            data-testid="catalog-types-empty"
            className="mt-6 rounded-3xl border border-dashed border-white/20 bg-[#101524] px-6 py-10 text-center text-lg leading-relaxed text-[#d0d8e8] sm:text-xl"
          >
            No video styles are loaded right now, so type your sentence above and press Make my video to start with our
            automatic style.
          </div>
        ) : (
          <div className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
            {types.map((t) => {
              const active = selectedTypeId === t.id;
              const tpl = templates.find((item) => item.id === t.default_template);
              const style = tpl?.caption_style;
              return (
                <button
                  key={t.id}
                  type="button"
                  data-testid={`video-type-${t.id}`}
                  aria-pressed={active}
                  onClick={() => handleSelectType(t.id)}
                  className={`group flex min-h-14 flex-col overflow-hidden rounded-3xl border text-left transition ${
                    active
                      ? "border-[#ff7857] bg-[#181f33] ring-2 ring-[#ff7857]"
                      : "border-white/15 bg-[#101524] hover:border-white/35 hover:bg-[#151c2e]"
                  }`}
                >
                  {/* Real template visual card (never a fake sample <video>) */}
                  <div
                    className="relative flex aspect-[16/10] w-full flex-col justify-between overflow-hidden p-4"
                    style={{ background: scene(t.default_template) }}
                  >
                    <span className="inline-flex self-start rounded-full bg-black/55 px-3 py-1 text-lg font-medium text-white backdrop-blur-sm">
                      {tpl?.name ?? t.default_template}
                    </span>

                    <span
                      className="inline-block self-start rounded-xl px-3 py-1.5 font-display text-lg font-bold tracking-tight"
                      style={{
                        color: style?.text_color ?? "#FFFFFF",
                        backgroundColor: style?.box_color ?? "rgba(0, 0, 0, 0.55)",
                      }}
                    >
                      {t.name}
                    </span>
                  </div>

                  <div className="flex flex-1 flex-col justify-between p-4">
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-display text-xl font-bold text-white">{t.name}</span>
                        {active ? (
                          <span className="rounded-full bg-[#e6502b] px-2.5 py-0.5 text-lg font-semibold text-white">
                            Chosen
                          </span>
                        ) : null}
                      </div>
                      <p className="mt-2 text-lg leading-snug text-[#c6d0e3]">{t.description}</p>
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
