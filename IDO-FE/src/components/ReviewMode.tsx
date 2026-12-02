import { CircleSlash, Sparkles, Wrench } from "lucide-react";
import type { ReviewMode } from "../types";

/** Short labels for how a review ran (badges, filters). */
export const REVIEW_MODE_LABEL: Record<ReviewMode, string> = {
  ai: "AI review",
  static_only_budget: "Static tools only: cost cap",
  static_only_oversized: "Static only: change too large",
  static_only_config: "Static only: AI switched off",
  static_only_llm_error: "Static only: AI unavailable",
  static_only: "Static tools only",
  skipped: "Skipped: nothing new",
};

/** One plain sentence per mode, used when the API sends no modeReason. */
export const REVIEW_MODE_EXPLAIN: Record<ReviewMode, string> = {
  ai: "The AI agents read the change, and the free static tools ran too.",
  static_only_budget:
    "Today's AI cost cap for this installation was reached, so only the free static tools (Semgrep, CodeQL) ran.",
  static_only_oversized: "The change was too large for the AI, so only the free static tools (Semgrep, CodeQL) ran.",
  static_only_config: "The AI is switched off for this deployment, so only the free static tools (Semgrep, CodeQL) ran.",
  static_only_llm_error: "The AI model could not be reached, so only the free static tools (Semgrep, CodeQL) ran.",
  static_only: "Only the free static tools (Semgrep, CodeQL) ran.",
  skipped: "Nothing new to review on this push, so Ido skipped it.",
};

export function reviewModeLabel(mode: string | null | undefined): string | null {
  if (!mode) return null;
  return REVIEW_MODE_LABEL[mode as ReviewMode] ?? mode.replace(/_/g, " ");
}

export function isStaticOnly(mode: string | null | undefined): boolean {
  return !!mode && mode.startsWith("static_only");
}

/** A small badge saying how a review ran. Renders nothing when the API did not say (older API). */
export function ReviewModeBadge({ mode, title }: { mode: string | null | undefined; title?: string }) {
  const label = reviewModeLabel(mode);
  if (!label) return null;
  const Icon = mode === "ai" ? Sparkles : mode === "skipped" ? CircleSlash : Wrench;
  return (
    <span
      className={`tag gap-1 whitespace-nowrap ${mode === "ai" ? "" : "!bg-transparent"}`}
      title={title ?? REVIEW_MODE_EXPLAIN[mode as ReviewMode]}
    >
      <Icon aria-hidden size={11} />
      {label}
    </span>
  );
}
