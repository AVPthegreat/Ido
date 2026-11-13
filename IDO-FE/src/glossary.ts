// Plain-English meanings of the terms the dashboard uses. One place, so the tooltips, the
// benchmark legend and the "How Ido works" page always say the same thing.

export const GLOSSARY = {
  precision:
    "Of the comments Ido posted, the share that pointed at a real bug. High precision means little noise.",
  recall: "Of the real bugs in the pull requests, the share Ido found. High recall means little is missed.",
  f1: "One number that balances precision and recall (their harmonic mean). 100% would be every bug found with no wrong comments.",
  fpr: "False-alarm rate: the share of bug-free pull requests where Ido still posted a comment. Lower is better.",
  grounding:
    "Line grounding: the share of posted comments anchored to the right file and line (within 2 lines). A comment on the wrong line is useless to a developer.",
  latency: "Median time from the start of a review to the posted result.",
  cost: "Average model cost of one review in US dollars. Static analysis costs nothing.",
  confidence: "How sure the reporting agent or tool was, from 0 to 100%. It ranks findings; it is not proof.",
  gate:
    "The verification gate: plain code (no AI) checks every finding: the file and lines are in the diff, the quoted evidence really is in the diff, confidence clears the floor, no duplicates. Findings that fail are stored but never posted.",
  verifier:
    "A second model re-reads each finding against the code and answers confirmed, plausible, uncertain or rejected. Only confirmed and plausible findings are posted.",
  severity:
    "How bad the problem is if it ships: critical (exploitable or data loss), high, medium, low (style or small risk).",
  dismissalRate:
    "Of the findings reviewers have decided on, the share they dismissed or marked false positive. A rising rate means Ido is getting noisier.",
  webhook: "GitHub tells Ido about pull-request events through a webhook. Active means events are arriving.",
  simulated: "A simulated (oracle) run checks the measuring machinery with perfect answers. It is not a model result.",
} as const;

export type GlossaryKey = keyof typeof GLOSSARY;

/** Resolve, dismiss, false positive and reopen: what each decision means and what Ido does next. */
export const DECISIONS = [
  {
    action: "RESOLVED",
    label: "Resolve",
    meaning: "The problem was real and has been fixed.",
    effect: "Closes the finding. Say how it was fixed, for example the commit.",
  },
  {
    action: "DISMISSED",
    label: "Dismiss",
    meaning: "Real, but not worth acting on here.",
    effect: "Closes the finding, and Ido will not raise the same thing again on this file.",
  },
  {
    action: "FALSE_POSITIVE",
    label: "False positive",
    meaning: "The finding is wrong: there is no problem.",
    effect: "Closes the finding, stops repeats on this file, and counts in the dismissal rate the team watches.",
  },
  {
    action: "REOPENED",
    label: "Reopen",
    meaning: "Undo the earlier decision.",
    effect: "Opens the finding again, and Ido may raise this kind of finding again.",
  },
] as const;

/** The review flow, step by step, as shown on the "How Ido works" page and the landing page. */
export const FLOW = [
  {
    title: "Pull request opened",
    body: "GitHub sends a webhook. Ido checks its signature, records the event in the audit trail and queues a review job.",
  },
  {
    title: "Static analysis",
    body: "Semgrep and CodeQL scan the changed files. Their results are facts the agents must take into account.",
  },
  {
    title: "Triage",
    body: "A small, cheap model reads the diff and picks which specialists are needed, so simple changes cost less.",
  },
  {
    title: "Specialist agents",
    body: "Security, logic and quality agents each review the diff with the static results and repository context.",
  },
  {
    title: "Gate and verifier",
    body: "Code checks every finding against the diff, then a verifier model re-reads it. Anything unproven is held back.",
  },
  {
    title: "Judge and post",
    body: "A judge merges duplicates and ranks by severity. Ido posts inline comments and one summary on the pull request.",
  },
  {
    title: "Human decision",
    body: "A reviewer resolves, dismisses or marks each finding false positive, on GitHub or here. Every decision is audited.",
  },
] as const;
