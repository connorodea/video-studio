"use client";

import { useState, type ReactNode } from "react";
import { Icon, type IconName } from "./Icon";

type TabId = "topic" | "upload" | "animated";

const TABS: { id: TabId; label: string; icon: IconName }[] = [
  { id: "topic", label: "Generate a video", icon: "spark" },
  { id: "upload", label: "Caption my video", icon: "upload" },
  { id: "animated", label: "Animated (16:9)", icon: "film" },
];

/** Generate a short from a topic, caption your own video, or make a long-form animated video. */
export function CreateTabs({ topic, upload, animated }: { topic: ReactNode; upload: ReactNode; animated: ReactNode }) {
  const [tab, setTab] = useState<TabId>("topic");
  return (
    <div className="space-y-8">
      <div role="tablist" aria-label="How to make the video" className="inline-flex rounded-xl bg-sunken p-1">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`panel-${t.id}`}
            onClick={() => setTab(t.id)}
            className={`inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition-colors ${
              tab === t.id ? "bg-surface text-ink shadow-sm ring-1 ring-line" : "text-muted hover:text-ink"
            }`}
          >
            <Icon name={t.icon} className="size-4" />
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "topic" ? topic : tab === "upload" ? upload : animated}
      </div>
    </div>
  );
}
