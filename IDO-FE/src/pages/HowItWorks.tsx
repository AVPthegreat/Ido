import {
  BadgeCheck,
  Bot,
  Code2,
  Filter,
  GitPullRequest,
  Gavel,
  History,
  LayoutDashboard,
  ScanSearch,
  UserCheck,
  type LucideIcon,
} from "lucide-react";
import { PageHeader } from "../components/ui";
import { FLOW } from "../glossary";

const STEP_ICONS: LucideIcon[] = [GitPullRequest, ScanSearch, Filter, Bot, BadgeCheck, Gavel, UserCheck];

/** The review flow as numbered steps; also used on the landing page. */
export function FlowSteps() {
  return (
    <ol className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {FLOW.map((step, i) => {
        const Icon = STEP_ICONS[i];
        return (
          <li key={step.title} className="card p-5">
            <div className="flex items-center gap-3">
              <span className="grid size-9 place-items-center rounded-full border border-white/15 bg-white/[0.06]">
                <Icon aria-hidden size={17} className="text-white/85" />
              </span>
              <span className="eyebrow">Step {i + 1}</span>
            </div>
            <h3 className="mt-4 text-base font-medium text-white">{step.title}</h3>
            <p className="mt-1.5 text-sm leading-relaxed text-white/70">{step.body}</p>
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
        description="What happens between a developer opening a pull request and a reviewer deciding on Ido's comments, and what this dashboard is for."
      />

      <section aria-labelledby="flow" className="rise">
        <h2 id="flow" className="eyebrow mb-3">
          The review, step by step
        </h2>
        <FlowSteps />
        <p className="mt-4 text-sm leading-relaxed text-white/65">
          Ido usually answers within about a minute. Large changes (over 1,000 changed lines or 20 files) get static
          analysis only, and the summary on the pull request says why. If the daily or monthly spending cap is reached,
          reviews fall back to static analysis the same way.
        </p>
      </section>

      <section aria-labelledby="why" className="mt-12">
        <h2 id="why" className="eyebrow mb-3">
          Why this dashboard
        </h2>
        <div className="grid gap-3 md:grid-cols-2">
          <div className="card p-6">
            <Code2 aria-hidden size={20} className="text-white/80" />
            <h3 className="mt-3 text-lg font-medium text-white">Developers work on the pull request</h3>
            <p className="mt-2 text-sm leading-relaxed text-white/70">
              Everything a developer needs arrives on GitHub: inline comments on the changed lines, one summary, and
              reply commands such as <code className="text-white/85">/ido resolve F-XXXXX &lt;reason&gt;</code>. They
              never have to open this dashboard.
            </p>
          </div>
          <div className="card p-6">
            <LayoutDashboard aria-hidden size={20} className="text-white/80" />
            <h3 className="mt-3 text-lg font-medium text-white">Leads and owners see the whole picture here</h3>
            <ul className="mt-2 space-y-1.5 text-sm leading-relaxed text-white/70">
              <li>
                <span className="text-white">Overview:</span> every repository and pull request, and what is still open.
              </li>
              <li>
                <span className="text-white">Decisions and audit:</span> who resolved or dismissed what, and why.
              </li>
              <li>
                <span className="text-white">Measured accuracy and cost:</span> how often Ido is right, and what a review
                costs.
              </li>
            </ul>
          </div>
        </div>
      </section>

      <section aria-labelledby="pages" className="mt-12">
        <h2 id="pages" className="eyebrow mb-3">
          The pages
        </h2>
        <dl className="card divide-y divide-white/10">
          {[
            ["Repositories", "Where the Ido GitHub App is installed, with webhook health and open findings per repository."],
            ["Pull requests", "Every reviewed pull request with its review state and findings by severity."],
            ["Pull request detail", "The findings themselves: evidence, who found them, the verifier's verdict, and the buttons to decide."],
            ["Audit trail", "An append-only record of every pipeline step and every human decision."],
            ["Benchmark", "Ido’s measured accuracy, speed and cost on 87 real open-source pull requests and 45 hand-built cases, against PR-Agent and static analysis alone. Open to everyone."],
          ].map(([name, text]) => (
            <div key={name} className="grid gap-1 px-5 py-3.5 sm:grid-cols-[12rem_1fr] sm:gap-4">
              <dt className="text-sm font-medium text-white">{name}</dt>
              <dd className="text-sm text-white/70">{text}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-4 flex items-center gap-2 text-sm text-white/65">
          <History aria-hidden size={15} /> Ido never merges or approves code: a person always makes that call.
        </p>
      </section>
    </>
  );
}
