// Plain-English names for audit actions, and the friendly groups the Audit trail filters by.
// Action names come from the backend (grep `action="` in src/ido).

const LABELS: Record<string, string> = {
  webhook_received: "GitHub sent an event",
  installation_created: "App installed on GitHub",
  installation_deleted: "App removed from GitHub",
  installation_suspend: "App suspended on GitHub",
  installation_unsuspend: "App resumed on GitHub",
  installation_callback: "Returned from the GitHub install page",
  repo_disabled: "Repository disabled",
  repo_deactivated: "Repository deactivated",
  job_created: "Review requested",
  job_enqueued: "Review queued",
  job_started: "Review started",
  job_finished: "Review finished",
  job_failed: "Review failed (will retry)",
  job_dead: "Review failed (gave up)",
  job_superseded: "Review replaced by a newer push",
  job_deferred_to: "Review handed to a newer job",
  job_config_error: "Repository settings file has errors",
  job_skipped_paused: "Review skipped: reviews paused",
  job_skipped_plan_limit: "Review skipped: plan limit reached",
  superseded_requeued: "Review re-queued after a newer push",
  pr_fetched: "Read the pull request from GitHub",
  context_built: "Gathered code context",
  review_planned: "Planned the review",
  chunked_review_planned: "Split a large change into parts",
  chunked_review_completed: "Reviewed all parts",
  cross_chunk_deduped: "Merged duplicate findings across parts",
  static_analysis_completed: "Static tools finished (Semgrep, CodeQL)",
  static_analysis_failed: "Static tools failed",
  static_fusion_completed: "Matched static and AI findings",
  triage_completed: "Triage picked what to check",
  specialists_completed: "AI specialist agents finished",
  verifier_completed: "Verifier re-checked the findings",
  judge_completed: "Judge chose what to post",
  gate_completed: "Verification gate checked the evidence",
  review_produced: "Review written",
  review_stored: "Review saved",
  review_posted: "Review posted on GitHub",
  review_skipped_duplicate: "Review skipped: already reviewed this commit",
  head_moved: "New commits arrived during the review",
  repeats_suppressed: "Held back findings already posted before",
  learnings_suppressed: "Held back findings people dismissed before",
  learning_recorded: "Learned from a decision",
  repo_categories_filtered: "Dropped categories the repository turned off",
  repo_config_issues: "Repository settings file has issues",
  injection_detected: "Ignored instructions hidden in the code",
  time_budget_stop: "Stopped at the time limit",
  failure_note_posted: "Posted a note that the review failed",
  plan_note_posted: "Posted a plan-limit note",
  rereview_paused_note: "Posted a note that re-reviews are paused",
  outcomes_observed: "Checked what happened to posted findings",
  outcomes_ignored: "Findings left without a reply",
  budget_exceeded: "Daily AI cost cap reached",
  diff_oversized: "Change too large for the AI",
  static_only_mode: "Ran static tools only",
  llm_unavailable: "AI model unavailable",
  paused_dropped: "Event dropped: reviews paused",
  finding_resolved: "Resolved a finding",
  finding_dismissed: "Dismissed a finding",
  finding_false_positive: "Marked a finding false positive",
  finding_reopened: "Reopened a finding",
  resolution_unauthorized: "Decision refused: no permission",
  reanalyze_requested: "Asked for a new review",
  rerequest_review: "Asked for a new review on GitHub",
  fix_requested: "Asked Ido for a fix",
  fix_applied: "Fix applied",
  fix_rejected: "Fix rejected",
  oauth_sign_in: "Signed in with GitHub",
  oauth_sign_out: "Signed out",
  oauth_sign_in_refused: "GitHub sign-in refused",
};

export function auditActionLabel(action: string): string {
  if (LABELS[action]) return LABELS[action];
  if (action.startsWith("rereview_")) return `Re-review skipped: ${action.slice(9).replace(/_/g, " ")}`;
  if (action.startsWith("installation_")) return `App ${action.slice(13).replace(/_/g, " ")} on GitHub`;
  const s = action.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export interface AuditGroup {
  key: string;
  label: string;
  test: (action: string) => boolean;
  /** Known actions in the group, used when the API cannot list the real ones (older API). */
  known: string[];
}

const LIMITS = ["budget_exceeded", "diff_oversized", "static_only_mode", "llm_unavailable", "time_budget_stop", "job_skipped_plan_limit", "job_skipped_paused", "paused_dropped"];
const DECIDED = ["finding_resolved", "finding_dismissed", "finding_false_positive", "finding_reopened", "reanalyze_requested", "rerequest_review"];

export const AUDIT_GROUPS: AuditGroup[] = [
  {
    key: "decisions",
    label: "People's decisions",
    test: (a) => a.startsWith("finding_") || DECIDED.includes(a) || a === "resolution_unauthorized",
    known: DECIDED,
  },
  {
    key: "limits",
    label: "Cost caps and limits",
    test: (a) => LIMITS.includes(a),
    known: LIMITS,
  },
  {
    key: "github",
    label: "GitHub events",
    test: (a) => a === "webhook_received" || a.startsWith("installation_") || a.startsWith("repo_d"),
    known: ["webhook_received", "installation_created", "installation_deleted", "installation_suspend", "installation_unsuspend"],
  },
  {
    key: "fixes",
    label: "Fixes",
    test: (a) => a.startsWith("fix_"),
    known: ["fix_requested", "fix_applied", "fix_rejected"],
  },
  {
    key: "accounts",
    label: "Sign-ins, teams and billing",
    test: (a) => a.startsWith("oauth_") || a.startsWith("tenant_") || a.startsWith("billing_"),
    known: ["oauth_sign_in", "oauth_sign_out"],
  },
  {
    key: "reviews",
    label: "Review steps",
    // everything else Ido does while reviewing
    test: () => true,
    known: [
      "job_created", "job_enqueued", "job_started", "job_finished", "job_failed", "job_dead", "pr_fetched", "context_built",
      "review_planned", "static_analysis_completed", "triage_completed", "specialists_completed", "verifier_completed",
      "judge_completed", "gate_completed", "review_produced", "review_posted", "review_skipped_duplicate", "head_moved",
      "outcomes_ignored", "outcomes_observed",
    ],
  },
];

/** The friendly group an action belongs to (the last group catches the rest). */
export function auditGroupOf(action: string): AuditGroup {
  return AUDIT_GROUPS.find((g) => g.test(action))!;
}
