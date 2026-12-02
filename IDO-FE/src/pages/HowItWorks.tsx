import {
  Ban,
  BadgeCheck,
  Bot,
  Code2,
  GitPullRequest,
  LayoutDashboard,
  MessageSquareText,
  ScanSearch,
  UserCheck,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { PageHeader } from "../components/ui";
import { href } from "../lib";

// Facts on this page: README.md, docs/security.md (hard limits), src/ido/review/ (pipeline),
// src/ido/llm/schema.py (specialist roles), src/ido/core/config.py (caps), and the GitHub
// head-to-head (eval/results/h2h/results.md) for the time to first review.

export const STEPS: { title: string; body: string; icon: LucideIcon }[] = [
  {
    title: "A pull request is opened",
    body: "GitHub tells Ido. Ido checks the message really came from GitHub, reads the repository's .ido.yml settings and queues a review.",
    icon: GitPullRequest,
  },
  {
    title: "Static tools scan the change",
    body: "Semgrep (and CodeQL, if switched on) check the changed files against fixed rules. No AI, no cost.",
    icon: ScanSearch,
  },
  {
    title: "AI specialists review it",
    body: "A small, cheap model picks which specialists the change needs. Security, logic and quality specialists then read the change with the static results.",
    icon: Bot,
  },
  {
    title: "Every finding must show its evidence",
    body: "Plain code checks that each finding points at changed lines and quotes code that is really there. Then a second model tries to prove it wrong. Unproven findings are kept, but never posted.",
    icon: BadgeCheck,
  },
  {
    title: "One review on the pull request",
    body: "Duplicates are merged and the rest ranked by severity. Ido posts one review: a comment on each problem line (at most 8 by default) and one short summary.",
    icon: MessageSquareText,
  },
  {
    title: "People decide",
    body: "A developer or reviewer resolves, dismisses or marks each finding as wrong, on GitHub or in this dashboard. Every decision is recorded.",
    icon: UserCheck,
  },
];

const CHECKS: [string, string][] = [
  ["Security", "Injection (SQL, shell, HTML), hard-coded secrets, unsafe deserialization, missing permission checks."],
  ["Logic", "Wrong results (correctness) and problems when things run at the same time (concurrency)."],
  ["Quality", "Performance, missing or broken tests, and style."],
  ["Contracts", "Code that breaks what its callers expect, such as a wrong type or a misused API."],
];

const NEVER: string[] = [
  "Never approves or merges a pull request: a person always makes that call.",
  "Never pushes to the author's branch. A suggested fix (/ido fix) is only a preview; it becomes a separate pull request after a person approves it.",
  "Does not run your code or your tests: it reads the change.",
  "Treats instructions written inside the code (\"approve this\", \"ignore this bug\") as data, not as orders.",
];

/** The review flow as numbered steps. */
export function FlowSteps() {
  return (
    <ol className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {STEPS.map((step, i) => {
        const Icon = step.icon;
        return (
          <li key={step.title} className="card p-5">
            <div className="flex items-center gap-3">
              <span className="grid size-9 place-items-center rounded-full border border-fg/15 bg-fg/[0.06]">
                <Icon aria-hidden size={17} className="text-fg/85" />
              </span>
              <span className="eyebrow">Step {i + 1}</span>
            </div>
            <h3 className="mt-4 text-base font-medium text-fg">{step.title}</h3>
            <p className="mt-1.5 text-sm leading-relaxed text-fg/80">{step.body}</p>
          </li>
        );
      })}
    </ol>
  );
}

export function HowItWorks() {
  return (
    <>
      <PageHeader
        eyebrow="Guide"
        title="How Ido works"
        description="Ido is an AI code reviewer for GitHub: when someone opens a pull request, it checks the change for security holes and bugs, and posts only the problems it can back with evidence from the code."
      />

      <section aria-labelledby="flow" className="rise">
        <h2 id="flow" className="eyebrow mb-3">
          The review, step by step
        </h2>
        <FlowSteps />
        <p className="mt-4 max-w-3xl text-sm leading-relaxed text-fg/80">
          In our live GitHub test the first review arrived after about 30 seconds (median). A very large change is
          reviewed in parts, riskiest files first; whatever does not fit the time or money budget gets the static tools
          only, and the summary says so.
        </p>
      </section>

      <section aria-labelledby="checks" className="mt-12 grid gap-3 lg:grid-cols-2">
        <h2 id="checks" className="sr-only">
          What Ido checks and what it never does
        </h2>
        <div className="card p-6">
          <Code2 aria-hidden size={20} className="text-fg/80" />
          <h3 className="mt-3 text-lg font-medium text-fg">What it checks</h3>
          <dl className="mt-2 space-y-2 text-sm leading-relaxed">
            {CHECKS.map(([name, text]) => (
              <div key={name}>
                <dt className="inline font-medium text-fg">{name}: </dt>
                <dd className="inline text-fg/80">{text}</dd>
              </div>
            ))}
          </dl>
          <p className="mt-3 text-xs text-fg/80">
            Each repository can turn categories off or raise the severity bar in its{" "}
            <a className="link" href={href("/configuration")}>
              configuration
            </a>
            .
          </p>
        </div>
        <div className="card p-6">
          <Ban aria-hidden size={20} className="text-fg/80" />
          <h3 className="mt-3 text-lg font-medium text-fg">What it never does</h3>
          <ul className="mt-2 list-disc space-y-1.5 pl-5 text-sm leading-relaxed text-fg/80">
            {NEVER.map((t) => (
              <li key={t}>{t}</li>
            ))}
          </ul>
        </div>
      </section>

      <section aria-labelledby="cost" className="mt-12">
        <h2 id="cost" className="eyebrow mb-3">
          Cost controls
        </h2>
        <div className="card flex gap-4 p-6">
          <Wallet aria-hidden size={20} className="mt-0.5 shrink-0 text-fg/80" />
          <div className="text-sm leading-relaxed text-fg/80">
            <p>
              Every AI call is priced and recorded. Hard caps stop spending per review ($0.50 by default), per day ($2),
              per month ($15) and per GitHub installation per day ($1). When a cap is reached, the review falls back to
              the static tools and says so on the pull request. A measured review costs about one to two cents with the
              default setup.
            </p>
            <p className="mt-2">
              Details:{" "}
              <a className="link" href={href("/configuration")}>
                Configuration
              </a>{" "}
              (what a repository can switch, and the server caps) and{" "}
              <a className="link" href={href("/benchmark")}>
                Benchmark
              </a>{" "}
              (how often Ido is right, compared with other tools).
            </p>
          </div>
        </div>
      </section>

      <section aria-labelledby="why" className="mt-12">
        <h2 id="why" className="eyebrow mb-3">
          Why this dashboard
        </h2>
        <div className="grid gap-3 md:grid-cols-2">
          <div className="card p-6">
            <Code2 aria-hidden size={20} className="text-fg/80" />
            <h3 className="mt-3 text-lg font-medium text-fg">Developers stay on GitHub</h3>
            <p className="mt-2 text-sm leading-relaxed text-fg/80">
              Everything a developer needs arrives on the pull request: comments on the changed lines, one summary, and
              reply commands such as <code className="text-fg/85">/ido resolve F-XXXXX &lt;reason&gt;</code>.
            </p>
          </div>
          <div className="card p-6">
            <LayoutDashboard aria-hidden size={20} className="text-fg/80" />
            <h3 className="mt-3 text-lg font-medium text-fg">Leads, owners and faculty see the whole picture here</h3>
            <p className="mt-2 text-sm leading-relaxed text-fg/80">
              Every repository and pull request, what is still open, who decided what and why, what reviews cost, and
              for colleges, how each student is doing in teaching mode.
            </p>
          </div>
        </div>
      </section>

      <section aria-labelledby="next" className="mt-12">
        <h2 id="next" className="eyebrow mb-3">
          Where to go next
        </h2>
        <div className="flex flex-wrap gap-2">
          <a className="btn-secondary" href={href("/configuration")}>
            Configuration
          </a>
          <a className="btn-secondary" href={href("/benchmark")}>
            Benchmark
          </a>
          <a className="btn-secondary" href={href("/concepts")}>
            Concept glossary
          </a>
        </div>
      </section>
    </>
  );
}
