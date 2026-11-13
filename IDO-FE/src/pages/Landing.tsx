import type { CSSProperties, ReactNode } from "react";
import { motion, MotionConfig } from "motion/react";
import {
  ArrowRight,
  CheckCircle2,
  AlertOctagon,
  FileCode2,
  BadgeCheck,
  Bot,
  ChevronDown,
  CircleDollarSign,
  GitPullRequest,
  History,
  ScanSearch,
  Timer,
  UserCheck,
  Download,
  Filter,
  Gavel,
  type LucideIcon,
} from "lucide-react";
import { FLOW } from "../glossary";

// The Ido landing page. UI v2 (13 Nov 2026): the video background is gone; the page follows the
// chosen visual concept (glass or clay, src/index.css + src/theme.ts) like the dashboard does.
// The wordmark and the tagline "Beyond linting. Into reasoning." stay the heart of the hero.

/** Measured on Ido's own 45-case benchmark (eval/results/bench/latest.json, 13 Nov 2026). */
// Real-world benchmark (eval/results/real/summary.json, real_v1, 13 Nov 2026), first run of each
// configuration, two decimals cut (not rounded up): multi 0.7706, single Sonnet 0.7857, single Haiku
// 0.7787, PR-Agent 0.6627, static 0.0. False alarms on the 27 clean PRs: multi 14.8%, single 11.1%,
// PR-Agent 70.4%. Single agent on Haiku: $0.00101 per review.
const REAL_F1 = [
  { name: "Ido single agent, Sonnet", value: 0.78 },
  { name: "Ido single agent, Haiku", value: 0.77 },
  { name: "Ido multi-agent", value: 0.77 },
  { name: "PR-Agent (Sonnet)", value: 0.66 },
  { name: "Static analysis only", value: 0.0 },
];

const DIFFERENT: { icon: LucideIcon; title: string; body: string }[] = [
  {
    icon: ScanSearch,
    title: "Static analysis first",
    body: "Semgrep and CodeQL run before any model. Their results are facts the agents must reason with, not guesses to ignore.",
  },
  {
    icon: Bot,
    title: "Specialist agents",
    body: "Security, logic and quality specialists each look for their own kind of bug, chosen per pull request by a triage step.",
  },
  {
    icon: BadgeCheck,
    title: "A verification gate",
    body: "Every finding must quote the diff and point at changed lines. A second model then tries to refute it. Unproven findings are never posted.",
  },
  {
    icon: UserCheck,
    title: "A human in charge",
    body: "Ido comments; it never approves or merges. A reviewer resolves, dismisses or rejects each finding, with a reason.",
  },
  {
    icon: History,
    title: "An audit trail",
    body: "Every webhook, review step and human decision is written to an append-only log that cannot be edited afterwards.",
  },
  {
    icon: CircleDollarSign,
    title: "Cost caps",
    body: "Hard limits per review, per day and per month. When a cap is reached, Ido falls back to static analysis and says so.",
  },
];

const STEP_ICONS: LucideIcon[] = [GitPullRequest, ScanSearch, Filter, Bot, BadgeCheck, Gavel, UserCheck];

// Clay tiles take a colour each (ignored by the glass theme, where tiles are frosted).
const TILE_COLOURS: [string, string][] = [
  ["#a28bff", "#6d4aff"],
  ["#7fe0c0", "#14a37f"],
  ["#ffb59a", "#f0643c"],
  ["#9cc4ff", "#3b6cf0"],
  ["#ffd27a", "#e89a12"],
  ["#f6a6d8", "#d9468f"],
  ["#8fd3f0", "#1c8fc0"],
];
const tile = (i: number) =>
  ({ "--tile-a": TILE_COLOURS[i % TILE_COLOURS.length][0], "--tile-b": TILE_COLOURS[i % TILE_COLOURS.length][1] }) as CSSProperties;

function Reveal({ children, className = "", delay = 0 }: { children: ReactNode; className?: string; delay?: number }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 24 }}
      whileInView={{ opacity: 1, y: 0 }}
      viewport={{ once: true, margin: "-60px" }}
      transition={{ duration: 0.7, ease: "easeOut", delay }}
      className={className}
    >
      {children}
    </motion.div>
  );
}

function Heading({ id, eyebrow, children }: { id: string; eyebrow: string; children: ReactNode }) {
  return (
    <>
      <p className="eyebrow">{eyebrow}</p>
      <h2 id={id} className="mt-4 max-w-4xl text-3xl font-semibold leading-[1.12] tracking-tight text-fg md:text-5xl">
        {children}
      </h2>
    </>
  );
}

function Section({ id, eyebrow, title, children }: { id: string; eyebrow: string; title: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mx-auto w-full max-w-6xl px-5 py-16 md:px-6 md:py-24">
      <Reveal>
        <Heading id={id} eyebrow={eyebrow}>
          {title}
        </Heading>
      </Reveal>
      <div className="mt-10 md:mt-12">{children}</div>
    </section>
  );
}

function Metric({ value, label, note }: { value: string; label: string; note: string }) {
  return (
    <div className="card card-hover p-6 md:p-7">
      <p className="font-display gradient-text whitespace-nowrap text-4xl font-semibold tracking-tight md:text-[2.6rem]">{value}</p>
      <p className="eyebrow mt-3">{label}</p>
      <p className="mt-2 text-sm leading-relaxed text-fg/75">{note}</p>
    </div>
  );
}

function F1Bars() {
  return (
    <figure className="card p-6 md:p-8">
      <figcaption className="eyebrow">F1 on 87 real pull requests</figcaption>
      <ul className="mt-6 space-y-5">
        {REAL_F1.map((r) => {
          const ido = r.name.startsWith("Ido");
          return (
            <li key={r.name}>
              <div className="flex items-baseline justify-between gap-3 text-sm">
                <span className={ido ? "font-semibold text-fg" : "text-fg/75"}>{r.name}</span>
                <span className="font-display tabular-nums font-semibold text-fg">{r.value.toFixed(2)}</span>
              </div>
              <div aria-hidden className="bar-track mt-2">
                <div className={`bar-fill${ido ? "" : " muted"}`} style={{ width: `${Math.max(r.value * 100, 1.5)}%` }} />
              </div>
            </li>
          );
        })}
      </ul>
      <p className="mt-6 text-xs leading-relaxed text-fg/70">
        F1 balances finding bugs with not crying wolf; 1.00 is perfect. Static tools alone found none of these bugs.
      </p>
    </figure>
  );
}

/** The hero's right side: what a review looks like (an illustration, labelled as an example). */
function ReviewPreview() {
  return (
    <div className="relative mx-auto w-full max-w-md lg:max-w-none" aria-label="Example of an Ido finding" role="img">
      <span aria-hidden className="orb float -right-6 -top-10 size-28" style={{ "--orb": "#a7f3d0", "--orb-deep": "#10b981" } as CSSProperties} />
      <span aria-hidden className="orb float -bottom-8 -left-8 size-20 [animation-delay:-2s]" style={{ "--orb": "#fed7aa", "--orb-deep": "#fb923c" } as CSSProperties} />
      <div className="card relative p-5 sm:p-6">
        <div className="flex flex-wrap items-center gap-2">
          <span className="sev sev-critical">
            <AlertOctagon aria-hidden size={13} /> critical
          </span>
          <span className="tag">security</span>
          <span className="ml-auto text-[11px] font-semibold uppercase tracking-[0.18em] text-fg/60">Example</span>
        </div>
        <p className="font-display mt-3 text-lg font-semibold leading-snug text-fg">SQL query built by string concatenation</p>
        <p className="mt-1.5 inline-flex items-center gap-1.5 text-xs text-fg/70">
          <FileCode2 aria-hidden size={13} /> <code>app/payments/refunds.py:42</code>
        </p>
        <pre className="code mt-3">{'cursor.execute("SELECT * FROM refunds WHERE id = " + rid)'}</pre>
        <div className="mt-4 grid grid-cols-3 gap-2 text-xs">
          {[
            ["Found by", "Semgrep + security agent"],
            ["Verifier", "Confirmed"],
            ["Gate", "6/6 checks"],
          ].map(([k, v]) => (
            <div key={k} className="min-w-0">
              <p className="eyebrow text-[10px]">{k}</p>
              <p className="mt-1 font-semibold text-fg">{v}</p>
            </div>
          ))}
        </div>
      </div>
      <div className="card absolute -bottom-10 right-4 hidden items-center gap-3 px-4 py-3 sm:flex">
        <CheckCircle2 aria-hidden size={18} className="text-ok" />
        <p className="text-xs leading-snug text-fg/85">
          <span className="font-semibold text-fg">You decide.</span> Resolve, dismiss or reject.
        </p>
      </div>
    </div>
  );
}

const STEPS = [
  { icon: Download, title: "Install the GitHub App", body: "Add Ido to the repositories you choose on GitHub. Nothing to install for developers." },
  { icon: GitPullRequest, title: "Open a pull request", body: "Work as usual. Ido starts on its own when a pull request is opened or updated." },
  { icon: Timer, title: "Read the review", body: "In about a minute, inline comments and a summary appear on the pull request." },
];

export function Landing() {
  return (
    <MotionConfig reducedMotion="user">
      <div aria-hidden className="ido-backdrop" />
      <main className="relative w-full overflow-x-hidden">
        <header className="mx-auto flex w-full max-w-6xl items-center justify-between px-5 pt-6 md:px-6">
          <span className="wordmark text-2xl font-semibold tracking-tight text-fg">Ido</span>
          <nav aria-label="Top" className="flex items-center gap-1">
            <a className="btn-ghost hidden sm:inline-flex" href="/dashboard#/how-it-works">
              How it works
            </a>
            <a className="btn-ghost hidden sm:inline-flex" href="/dashboard#/benchmark">
              Benchmark
            </a>
            <a className="btn-secondary" href="/dashboard">
              Dashboard
            </a>
          </nav>
        </header>

        <section className="mx-auto grid min-h-[calc(100svh-5rem)] w-full max-w-6xl items-center gap-14 px-5 pb-24 pt-10 grid-cols-[minmax(0,1fr)] md:px-6 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,0.9fr)] lg:pb-16">
          <motion.div initial={{ opacity: 0, y: 30 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.9, ease: "easeOut" }}>
            <p className="chip">
              <Bot aria-hidden size={14} /> Multi-agent pull-request review for GitHub
            </p>
            <h1 className="wordmark gradient-text mt-6 text-[7rem] font-semibold leading-[0.9] tracking-[-0.04em] sm:text-[9rem] lg:text-[11rem]">
              Ido
            </h1>
            <p className="font-display mt-5 text-2xl font-semibold leading-tight tracking-tight text-fg sm:text-3xl md:text-4xl">
              Beyond linting. Into reasoning.
            </p>
            <p className="mt-5 max-w-xl text-base leading-relaxed text-fg/80 md:text-lg">
              Static analysis, a team of specialist AI agents and a verification gate review every pull request. Only
              findings grounded in the diff are posted, and a person makes every decision.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a href="/dashboard" className="btn-primary px-6 py-3 text-[15px]">
                Open dashboard <ArrowRight size={16} aria-hidden="true" />
              </a>
              <a href="#results-title" className="btn-secondary px-5 py-3 text-[15px]">
                See the results
              </a>
            </div>
          </motion.div>
          <motion.div initial={{ opacity: 0, y: 40, scale: 0.97 }} animate={{ opacity: 1, y: 0, scale: 1 }} transition={{ duration: 1, ease: "easeOut", delay: 0.2 }}>
            <ReviewPreview />
          </motion.div>
          <a href="#what" className="btn-ghost col-span-full mx-auto -mt-6 hidden flex-col text-[11px] uppercase tracking-[0.3em] lg:inline-flex">
            Learn more
            <ChevronDown size={16} aria-hidden="true" />
          </a>
        </section>

        <section id="what" aria-labelledby="what-title" className="mx-auto w-full max-w-6xl px-5 py-16 md:px-6 md:py-24">
          <Reveal className="card p-7 md:p-12">
            <Heading id="what-title" eyebrow="What Ido is">
              A pull-request reviewer that has to prove what it says.
            </Heading>
            <p className="mt-6 max-w-3xl text-lg leading-relaxed text-fg/80 md:text-xl">
              Ido is a GitHub App. When a pull request is opened, it runs static analysis, sends the diff to a team of
              specialist AI agents, and checks every finding against the code before posting it. Only findings it can
              ground in the diff reach the developer. A person decides what happens next, and every step is recorded.
            </p>
          </Reveal>
        </section>

        <Section id="flow-title" eyebrow="How it works" title="From pull request to decision in seven steps.">
          <ol className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {FLOW.map((step, i) => {
              const Icon = STEP_ICONS[i];
              return (
                <motion.li
                  key={step.title}
                  initial={{ opacity: 0, y: 24 }}
                  whileInView={{ opacity: 1, y: 0 }}
                  viewport={{ once: true, margin: "-40px" }}
                  transition={{ duration: 0.6, ease: "easeOut", delay: (i % 4) * 0.08 }}
                  className="card card-hover p-6"
                >
                  <div className="flex items-center justify-between">
                    <span className="icon-tile" style={tile(i)}>
                      <Icon size={19} aria-hidden="true" />
                    </span>
                    <span className="font-display text-sm font-semibold text-fg/55">{String(i + 1).padStart(2, "0")}</span>
                  </div>
                  <h3 className="mt-5 text-lg font-semibold text-fg">{step.title}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-fg/75">{step.body}</p>
                </motion.li>
              );
            })}
            <li className="flex items-end rounded-[var(--radius-card)] border-2 border-dashed border-fg/20 p-6">
              <p className="text-sm leading-relaxed text-fg/80">
                <Timer size={18} aria-hidden="true" className="mb-3 text-fg/80" />
                The whole review usually takes about a minute.
              </p>
            </li>
          </ol>
        </Section>

        <Section id="diff-title" eyebrow="What makes it different" title="Reasoning you can check, with a person in charge.">
          <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {DIFFERENT.map(({ icon: Icon, title, body }, i) => (
              <motion.li
                key={title}
                initial={{ opacity: 0, y: 24 }}
                whileInView={{ opacity: 1, y: 0 }}
                viewport={{ once: true, margin: "-40px" }}
                transition={{ duration: 0.6, ease: "easeOut", delay: (i % 3) * 0.08 }}
                className="card card-hover p-7"
              >
                <span className="icon-tile" style={tile(i + 2)}>
                  <Icon size={19} aria-hidden="true" />
                </span>
                <h3 className="mt-5 text-lg font-semibold text-fg">{title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-fg/75">{body}</p>
              </motion.li>
            ))}
          </ul>
        </Section>

        <section aria-labelledby="results-title" className="mx-auto w-full max-w-6xl px-5 py-16 md:px-6 md:py-24">
          <Reveal>
            <Heading id="results-title" eyebrow="Measured results">
              Ido beats PR-Agent on quality, with 4–6× fewer false alarms, and can run at 1/10th of a cent per review.
            </Heading>
            <p className="mt-5 text-sm text-fg/75">
              Measured on 87 real bug fixes from 52 open-source projects, Nov 2026.{" "}
              <a className="link" href="/dashboard#/benchmark">
                See the method and every number
              </a>
            </p>
          </Reveal>
          <Reveal className="mt-12 grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <div className="grid gap-4 sm:grid-cols-2">
              <Metric value="0.77" label="F1, Ido multi-agent" note="PR-Agent scored 0.66 on the same 87 pull requests." />
              <Metric value="15% vs 70%" label="False alarms" note="Clean pull requests flagged: Ido multi-agent 15%, single agent 11%; PR-Agent 70%." />
              <Metric value="$0.001" label="Per review, single agent on Haiku" note="F1 0.77 and 0.80 over two runs. On Sonnet, about $0.01." />
              <Metric value="100%" label="Line grounding" note="Every Ido comment pointed at the right lines. PR-Agent: 77%." />
            </div>
            <F1Bars />
          </Reveal>
          <Reveal className="mt-4">
            <div className="card p-6 md:p-8">
              <p className="eyebrow">Synthetic benchmark (45 hand-built cases)</p>
              <p className="mt-3 text-sm leading-relaxed text-fg/80">
                On Ido's own set of 37 planted bugs and 9 clean pull requests: F1 0.98 with a single agent and 0.94 with
                the multi-agent pipeline (every planted bug found), no false alarms, about $0.01 per review. Static
                analysis alone: F1 0.31. Planted bugs are easier than real ones, which is why the real-world test above
                is the one to trust.
              </p>
            </div>
          </Reveal>
        </section>

        <Section id="start-title" eyebrow="How to start" title="Three steps. No new tool for developers.">
          <ol className="grid gap-4 md:grid-cols-3">
            {STEPS.map(({ icon: Icon, title, body }, i) => (
              <li key={title} className="card card-hover p-7">
                <div className="flex items-center justify-between">
                  <span className="icon-tile" style={tile(i * 2 + 1)}>
                    <Icon size={19} aria-hidden="true" />
                  </span>
                  <span className="eyebrow">Step {i + 1}</span>
                </div>
                <h3 className="mt-5 text-lg font-semibold text-fg">{title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-fg/75">{body}</p>
              </li>
            ))}
          </ol>
          <div className="mt-10 flex flex-wrap gap-3">
            <a href="/dashboard" className="btn-primary px-6 py-3 text-[15px]">
              Open dashboard <ArrowRight size={16} aria-hidden="true" />
            </a>
            <a href="/dashboard#/how-it-works" className="btn-secondary px-5 py-3 text-[15px]">
              How Ido works
            </a>
          </div>
        </Section>

        <Section id="team-title" eyebrow="The team" title="Built by team G66.">
          <ul className="grid gap-4 sm:grid-cols-2">
            {[
              { name: "Anant Vardhan Pandey", role: "Product, backend and deployment" },
              { name: "Pranjal Thange", role: "Agents, static analysis and evaluation" },
            ].map((p, i) => (
              <li key={p.name} className="card flex items-center gap-5 p-7">
                <span aria-hidden="true" className="icon-tile font-display size-14 rounded-full text-lg font-semibold" style={tile(i * 3)}>
                  {p.name
                    .split(" ")
                    .filter((_, j, a) => j === 0 || j === a.length - 1)
                    .map((w) => w[0])
                    .join("")}
                </span>
                <div>
                  <p className="font-display text-lg font-semibold text-fg">{p.name}</p>
                  <p className="eyebrow mt-1">{p.role}</p>
                </div>
              </li>
            ))}
          </ul>
        </Section>

        <footer className="mt-8 border-t border-fg/12">
          <div className="mx-auto flex w-full max-w-6xl flex-col gap-6 px-5 py-12 md:flex-row md:items-end md:justify-between md:px-6">
            <div>
              <p className="wordmark text-3xl font-semibold tracking-tight text-fg">Ido</p>
              <p className="eyebrow mt-2">Beyond linting. Into reasoning.</p>
            </div>
            <nav aria-label="Footer" className="flex flex-wrap gap-x-6 gap-y-2 text-sm font-medium text-fg/80">
              <a className="hover:text-fg" href="/dashboard">
                Dashboard
              </a>
              <a className="hover:text-fg" href="/dashboard#/how-it-works">
                How it works
              </a>
              <a className="hover:text-fg" href="/dashboard#/benchmark">
                Benchmark
              </a>
            </nav>
            <p className="text-xs text-fg/70">Team G66 · 2026. Ido comments; people decide.</p>
          </div>
        </footer>
      </main>
    </MotionConfig>
  );
}
