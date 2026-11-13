import type { ReactNode } from "react";
import { motion, MotionConfig } from "motion/react";
import {
  ArrowRight,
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

// The original Ido landing page (IDO-FE, 30 Aug, commit 4a94df4), kept exactly as designed: the video
// background, the liquid-glass card and the tagline. The "Coming Soon" badge is now the way into the
// dashboard, which lives at /dashboard. The sections below the hero (Nov 13) use the same language:
// black, liquid glass, uppercase wide-tracked labels, white text in opacity steps.
const VideoBg = () => {
  return (
    <video
      className="fixed inset-0 w-full h-full object-cover z-[0]"
      autoPlay
      loop
      muted
      playsInline
      aria-hidden="true"
      src="https://d8j0ntlcm91z4.cloudfront.net/user_38xzZboKViGWJOttwIXH07lWA1P/hf_20260429_114316_1c7889ad-2885-410e-b493-98119fee0ddb.mp4"
    />
  );
};

/** Measured on Ido's own 45-case benchmark (eval/results/bench/latest.json, 13 Nov 2026). */
const RESULTS = { singleF1: 0.99, multiF1: 0.95, staticF1: 0.32 };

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

function Section({ id, eyebrow, title, children }: { id: string; eyebrow: string; title: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mx-auto w-full max-w-6xl px-6 py-20 md:py-28">
      <Reveal>
        <p className="text-xs uppercase tracking-[0.3em] text-white/60">{eyebrow}</p>
        <h2 id={id} className="mt-4 max-w-3xl text-3xl font-medium leading-tight tracking-tight text-white md:text-5xl">
          {title}
        </h2>
      </Reveal>
      <div className="mt-12">{children}</div>
    </section>
  );
}

function Metric({ value, label, note }: { value: string; label: string; note: string }) {
  return (
    <div className="liquid-glass rounded-3xl p-6 md:p-8">
      <p className="text-5xl font-medium tracking-tight text-white md:text-6xl">{value}</p>
      <p className="mt-3 text-xs uppercase tracking-[0.22em] text-white/75">{label}</p>
      <p className="mt-2 text-sm leading-relaxed text-white/65">{note}</p>
    </div>
  );
}

function F1Bars() {
  const rows = [
    { name: "Single agent + gate", value: RESULTS.singleF1 },
    { name: "Multi-agent (full pipeline)", value: RESULTS.multiF1 },
    { name: "Static analysis only", value: RESULTS.staticF1 },
  ];
  return (
    <figure className="liquid-glass rounded-3xl p-6 md:p-8">
      <figcaption className="text-xs uppercase tracking-[0.22em] text-white/75">F1 score by configuration</figcaption>
      <ul className="mt-6 space-y-5">
        {rows.map((r) => (
          <li key={r.name}>
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className="text-white/80">{r.name}</span>
              <span className="tabular-nums text-white">{r.value.toFixed(2)}</span>
            </div>
            <div aria-hidden className="mt-2 h-1.5 overflow-hidden rounded-full bg-white/10">
              <div className="h-full rounded-full bg-white/80" style={{ width: `${r.value * 100}%` }} />
            </div>
          </li>
        ))}
      </ul>
      <p className="mt-6 text-xs leading-relaxed text-white/60">
        The project target is 0.75. Static tools alone are precise but miss most logic bugs; the agents find them.
      </p>
    </figure>
  );
}

export function Landing() {
  return (
    <MotionConfig reducedMotion="user">
      <main className="ido-landing relative w-full overflow-x-hidden selection:bg-white/20 selection:text-white">
        <VideoBg />

        {/* The hero, exactly as designed. */}
        <section className="relative w-full min-h-screen flex flex-col items-center justify-center px-6">
          <motion.div
            initial={{ opacity: 0, y: 40, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            transition={{ duration: 1, ease: "easeOut" }}
            className="liquid-glass relative rounded-3xl w-full max-w-md p-10 md:p-14 text-center text-white"
          >
            <h1 className="text-6xl md:text-7xl font-medium tracking-tight text-white">Ido</h1>

            <p className="text-base md:text-lg text-white/70 mt-4 uppercase tracking-widest">
              Beyond linting. Into reasoning.
            </p>

            <div className="mt-10 flex justify-center">
              <motion.a
                href="/dashboard"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: 1, delay: 0.6 }}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-full text-xs uppercase tracking-widest text-white/80 border border-white/15 bg-white/5 hover:bg-white/10 hover:text-white transition-colors"
              >
                Open dashboard
                <ArrowRight size={14} aria-hidden="true" />
              </motion.a>
            </div>
          </motion.div>

          <motion.a
            href="#what"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 1, delay: 1.4 }}
            className="absolute bottom-8 inline-flex flex-col items-center gap-1 rounded-full px-3 py-2 text-[11px] uppercase tracking-[0.3em] text-white/60 hover:text-white"
          >
            Learn more
            <ChevronDown size={16} aria-hidden="true" />
          </motion.a>
        </section>

        {/* Below the hero: the video fades into black so the text stays readable. */}
        <div
          className="relative z-10"
          style={{
            background:
              "linear-gradient(to bottom, rgba(0,0,0,0) 0, rgba(0,0,0,0.78) 14rem, rgba(0,0,0,0.9) 40rem, #000 100%)",
          }}
        >
          <section id="what" aria-labelledby="what-title" className="mx-auto w-full max-w-6xl px-6 pb-16 pt-28 md:pt-40">
            <Reveal>
              <p className="text-xs uppercase tracking-[0.3em] text-white/60">What Ido is</p>
              <h2 id="what-title" className="mt-4 max-w-4xl text-3xl font-medium leading-tight tracking-tight text-white md:text-5xl">
                A pull-request reviewer that has to prove what it says.
              </h2>
              <p className="mt-6 max-w-3xl text-lg leading-relaxed text-white/75 md:text-xl">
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
                    className="liquid-glass rounded-3xl p-6"
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-xs uppercase tracking-[0.25em] text-white/60">
                        {String(i + 1).padStart(2, "0")}
                      </span>
                      <Icon size={18} aria-hidden="true" className="text-white/70" />
                    </div>
                    <h3 className="mt-6 text-lg font-medium text-white">{step.title}</h3>
                    <p className="mt-2 text-sm leading-relaxed text-white/70">{step.body}</p>
                  </motion.li>
                );
              })}
              <li className="flex items-end rounded-3xl border border-dashed border-white/15 p-6">
                <p className="text-sm leading-relaxed text-white/70">
                  <Timer size={16} aria-hidden="true" className="mb-3 text-white/70" />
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
                  className="liquid-glass rounded-3xl p-7"
                >
                  <span className="grid size-10 place-items-center rounded-full border border-white/15 bg-white/5">
                    <Icon size={18} aria-hidden="true" className="text-white/85" />
                  </span>
                  <h3 className="mt-6 text-lg font-medium text-white">{title}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-white/70">{body}</p>
                </motion.li>
              ))}
            </ul>
          </Section>

          <Section id="results-title" eyebrow="Measured results" title="Measured, not promised.">
            <Reveal className="grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
              <div className="grid gap-4 sm:grid-cols-2">
                <Metric value="0.99" label="F1, single agent" note="Precision 100%, recall 97%." />
                <Metric value="100%" label="Recall, multi-agent" note="Every planted bug found. F1 0.95." />
                <Metric value="0%" label="False alarms" note="No comment on any of the 9 bug-free pull requests." />
                <Metric value="$0.01" label="Per review, about" note="Model cost per pull request. Static analysis is free." />
              </div>
              <F1Bars />
            </Reveal>
            <p className="mt-6 max-w-3xl text-sm leading-relaxed text-white/65">
              Measured on Ido's own 45-case benchmark (bench_v1): hand-built pull requests with 37 planted, labelled bugs
              and 9 clean ones. Results on your code will differ. A benchmark on real-world pull requests is in progress;
              its numbers will be published when they are measured.
            </p>
          </Section>

          <Section id="start-title" eyebrow="How to start" title="Three steps. No new tool for developers.">
            <ol className="grid gap-4 md:grid-cols-3">
              {[
                {
                  icon: Download,
                  title: "Install the GitHub App",
                  body: "Add Ido to the repositories you choose on GitHub. Nothing to install for developers.",
                },
                {
                  icon: GitPullRequest,
                  title: "Open a pull request",
                  body: "Work as usual. Ido starts on its own when a pull request is opened or updated.",
                },
                {
                  icon: Timer,
                  title: "Read the review",
                  body: "In about a minute, inline comments and a summary appear on the pull request.",
                },
              ].map(({ icon: Icon, title, body }, i) => (
                <li key={title} className="liquid-glass rounded-3xl p-7">
                  <div className="flex items-center justify-between">
                    <span className="text-xs uppercase tracking-[0.25em] text-white/60">Step {i + 1}</span>
                    <Icon size={18} aria-hidden="true" className="text-white/70" />
                  </div>
                  <h3 className="mt-6 text-lg font-medium text-white">{title}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-white/70">{body}</p>
                </li>
              ))}
            </ol>
            <div className="mt-10 flex flex-wrap gap-3">
              <a
                href="/dashboard"
                className="inline-flex items-center gap-2 rounded-full bg-white px-5 py-2.5 text-xs uppercase tracking-widest text-black transition-colors hover:bg-white/85"
              >
                Open dashboard <ArrowRight size={14} aria-hidden="true" />
              </a>
              <a
                href="/dashboard#/how-it-works"
                className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/5 px-5 py-2.5 text-xs uppercase tracking-widest text-white/80 transition-colors hover:bg-white/10 hover:text-white"
              >
                How Ido works
              </a>
            </div>
          </Section>

          <Section id="team-title" eyebrow="The team" title="Built by team G66.">
            <ul className="grid gap-4 sm:grid-cols-2">
              {[
                { name: "Anant Vardhan Pandey", role: "Product, backend and deployment" },
                { name: "Pranjal Thange", role: "Agents, static analysis and evaluation" },
              ].map((p) => (
                <li key={p.name} className="liquid-glass flex items-center gap-5 rounded-3xl p-7">
                  <span
                    aria-hidden="true"
                    className="grid size-14 shrink-0 place-items-center rounded-full border border-white/15 bg-white/5 text-lg text-white"
                  >
                    {p.name
                      .split(" ")
                      .filter((_, i, a) => i === 0 || i === a.length - 1)
                      .map((w) => w[0])
                      .join("")}
                  </span>
                  <div>
                    <p className="text-lg font-medium text-white">{p.name}</p>
                    <p className="mt-1 text-xs uppercase tracking-[0.2em] text-white/60">{p.role}</p>
                  </div>
                </li>
              ))}
            </ul>
          </Section>

          <footer className="border-t border-white/10">
            <div className="mx-auto flex w-full max-w-6xl flex-col gap-6 px-6 py-12 md:flex-row md:items-end md:justify-between">
              <div>
                <p className="text-3xl font-medium tracking-tight text-white">Ido</p>
                <p className="mt-2 text-xs uppercase tracking-widest text-white/60">Beyond linting. Into reasoning.</p>
              </div>
              <nav aria-label="Footer" className="flex flex-wrap gap-x-6 gap-y-2 text-xs uppercase tracking-widest text-white/70">
                <a className="hover:text-white" href="/dashboard">
                  Dashboard
                </a>
                <a className="hover:text-white" href="/dashboard#/how-it-works">
                  How it works
                </a>
                <a className="hover:text-white" href="/dashboard#/benchmark">
                  Benchmark
                </a>
              </nav>
              <p className="text-xs text-white/60">Team G66 · 2026. Ido comments; people decide.</p>
            </div>
          </footer>
        </div>
      </main>
    </MotionConfig>
  );
}
