import {
  createElement,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from "react";
import { FLOW } from "../glossary";
import { IndustryShort } from "../components/Industry";
import { TechStack } from "../components/TechStack";
import { Closing } from "../components/Closing";
import { NumbersExplained, SingleVsMulti } from "../components/NumbersExplained";
import { useLandingTheme } from "../lp";
import { DASHBOARD_HREF, SiteNav, pageHref } from "../siteNav";

// The Ido landing page. Look (Dec 2026): highlighter yellow, ink and cream, sticker cards.
// All styling lives in src/landing.css, scoped under .lp, so the dashboard is untouched.
// The wordmark and the tagline "Finds the bug. Proves it." stay the heart of the hero.

/** Real-world benchmark (eval/results/real/results.md, real_v1, 13 Nov 2026), first run of each
 *  configuration, rounded to two decimals as in docs/report/real_world.md and FINAL_REPORT 8.5:
 *  single Sonnet 0.786, single Haiku 0.779, multi 0.771, PR-Agent 0.663, static 0.0. False alarms on
 *  the 27 clean PRs: multi 14.8%, single 11.1%, PR-Agent 70.4%. Single agent on Haiku: $0.00101 per
 *  review. Line grounding: Ido 100% on every run, PR-Agent 77%. */
const REAL_F1 = [
  { name: "Ido single agent, Sonnet", value: 0.79, ido: true },
  { name: "Ido single agent, Haiku", value: 0.78, ido: true },
  { name: "Ido multi-agent", value: 0.77, ido: true },
  { name: "PR-Agent (Sonnet)", value: 0.66, ido: false },
  { name: "Static analysis only", value: 0.0, ido: false },
];

// ---------------------------------------------------------------------------------------------
// small hooks

/** Runs `cb` once now and again (at most once per frame) on scroll and resize. */
function useScrollFrame(cb: () => void): void {
  const latest = useRef(cb);
  useEffect(() => {
    latest.current = cb;
  });
  useEffect(() => {
    let raf = 0;
    const run = () => {
      raf = 0;
      latest.current();
    };
    const on = () => {
      if (!raf) raf = requestAnimationFrame(run);
    };
    window.addEventListener("scroll", on, { passive: true });
    window.addEventListener("resize", on);
    run();
    return () => {
      window.removeEventListener("scroll", on);
      window.removeEventListener("resize", on);
      if (raf) cancelAnimationFrame(raf);
    };
  }, []);
}

/** True once the element has been on screen (stays true). Without IntersectionObserver: true. */
function useInView(ref: RefObject<HTMLElement | null>, threshold = 0.15): boolean {
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (typeof IntersectionObserver === "undefined") {
      setSeen(true);
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setSeen(true);
          io.disconnect();
        }
      },
      { threshold },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [ref, threshold]);
  return seen;
}

const prefersReducedMotion = () =>
  typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

// ---------------------------------------------------------------------------------------------
// building blocks

/** Fades and lifts its content in the first time it scrolls into view. */
function Rv({
  as = "div",
  className = "",
  style,
  children,
}: {
  as?: "div" | "li" | "p" | "h2" | "figure";
  className?: string;
  style?: CSSProperties;
  children: ReactNode;
}) {
  const ref = useRef<HTMLElement | null>(null);
  const seen = useInView(ref);
  return createElement(as, { ref, className: `lp-rv${seen ? " lp-in" : ""} ${className}`.trim(), style }, children);
}

/** A number that counts up the first time it scrolls into view. Shows the final value otherwise. */
function Count({ to, decimals = 0, prefix = "", suffix = "" }: { to: number; decimals?: number; prefix?: string; suffix?: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const seen = useInView(ref, 0.4);
  const [v, setV] = useState(to);
  useEffect(() => {
    if (!seen || prefersReducedMotion()) return;
    let raf = 0;
    const t0 = performance.now();
    const tick = (t: number) => {
      const p = Math.min((t - t0) / 1200, 1);
      setV(to * (1 - Math.pow(1 - p, 3)));
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    setV(0);
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [seen, to]);
  return (
    <span ref={ref}>
      {prefix}
      {v.toFixed(decimals)}
      {suffix}
    </span>
  );
}

function Kicker({ children }: { children: ReactNode }) {
  return (
    <Rv as="p" className="lp-kick">
      {children}
    </Rv>
  );
}

// ---------------------------------------------------------------------------------------------
// hero: spot the bug

type Bug = { sev: "cr" | "hi" | "md"; label: string; agent: string; title: string; body: string; src: string; checks: string[] };

const BUGS: Bug[] = [
  {
    sev: "cr",
    label: "critical",
    agent: "security",
    title: "SQL query built by string concatenation",
    body: "rid goes straight into the query text. Use a parameterised query.",
    src: "Semgrep + security agent",
    checks: ["Quotes diff", "Changed line", "Semgrep hit", "Refute failed", "Severity", "Not a dup"],
  },
  {
    sev: "hi",
    label: "high",
    agent: "logic",
    title: "Off-by-one in loop bound",
    body: "range(len(items) + 1) reads one past the end and raises IndexError on every refund.",
    src: "Logic agent",
    checks: ["Quotes diff", "Changed line", "Refute failed", "Severity", "Not a dup", "Repro reasoned"],
  },
  {
    sev: "md",
    label: "medium",
    agent: "quality",
    title: "Failed charge-back is silently swallowed",
    body: "A broad except with pass hides gateway errors. The refund is reported as done.",
    src: "Quality agent",
    checks: ["Quotes diff", "Changed line", "Refute failed", "Severity", "Not a dup", "Impact stated"],
  },
];

// bug: index into BUGS; null: nothing wrong; clean: the one line Ido must stay quiet about
const LINES: { text: string; bug: number | null; clean?: boolean }[] = [
  { text: "def refund_order(rid, items):", bug: null },
  { text: '    query = "SELECT * FROM refunds WHERE id = " + rid', bug: 0 },
  { text: "    order = db.execute(query).fetchone()", bug: null },
  { text: "    total = 0", bug: null },
  { text: "    for i in range(len(items) + 1):", bug: 1 },
  { text: "        total += items[i].price", bug: null },
  { text: "    try:", bug: null },
  { text: "        gateway.charge_back(order.card, total)", bug: null },
  { text: "    except Exception:", bug: 2 },
  { text: "        pass", bug: 2 },
  { text: '    return {"refunded": total}', bug: null, clean: true },
];

function SpotTheBug() {
  const [found, setFound] = useState<number[]>([]);
  const [feed, setFeed] = useState<Array<number | "quiet">>([]);
  const [missed, setMissed] = useState(false);
  const quiet = feed.includes("quiet");

  function pick(i: number, el: HTMLElement) {
    const line = LINES[i];
    if (line.clean) {
      setMissed(false);
      setFeed((f) => (f.includes("quiet") ? f : ["quiet", ...f]));
      return;
    }
    if (line.bug === null) {
      setMissed(true);
      if (typeof el.animate === "function" && !prefersReducedMotion()) {
        el.animate([{ transform: "translateX(0)" }, { transform: "translateX(-6px)" }, { transform: "translateX(6px)" }, { transform: "none" }], {
          duration: 260,
        });
      }
      return;
    }
    const b = line.bug;
    setMissed(false);
    setFound((f) => (f.includes(b) ? f : [...f, b]));
    setFeed((f) => (f.includes(b) ? f : [b, ...f]));
  }

  const hint =
    found.length === 3
      ? "All 3 found."
      : missed
        ? "Nothing flagged on that line. Keep looking."
        : found.length > 0
          ? `${found.length} of 3 found`
          : "Can you spot the 3 bugs? Click a line.";

  return (
    <div className="lp-game" id="game">
      <div className="lp-panel">
        <div className="lp-bar">
          <i />
          <i />
          <i />
          <span style={{ marginLeft: 8 }}>app/payments/refunds.py</span>
          <b>PR #212 · example</b>
        </div>
        <div className="lp-code" role="group" aria-label="Example pull request diff. Select a line to see what Ido says about it.">
          {LINES.map((l, i) => {
            const hit = l.bug !== null && found.includes(l.bug);
            const cls = `lp-ln${hit ? " lp-hit" : ""}${l.clean && quiet ? " lp-clean" : ""}`;
            return (
              <button key={i} type="button" className={cls} onClick={(e) => pick(i, e.currentTarget)}>
                <span className="lp-ln-n" aria-hidden="true">
                  {40 + i}
                </span>
                <code>{l.text}</code>
              </button>
            );
          })}
        </div>
        <div className="lp-hint">
          <span>{hint}</span>
          <span className="lp-dots" aria-hidden="true">
            {[0, 1, 2].map((d) => (
              <i key={d} className={d < found.length ? "lp-on" : ""} />
            ))}
          </span>
        </div>
      </div>

      <div className="lp-side" aria-live="polite">
        {found.length === 3 && (
          <div className="lp-win">
            <b>You found all three. So did Ido, in about a minute.</b>
            <p>…and it kept quiet about the one clean line. Scroll to see how it decides.</p>
          </div>
        )}
        {feed.length === 0 && (
          <div className="lp-empty">
            Ido&apos;s findings show up here.
            <small>One line in this file is perfectly fine. Ido knows that too.</small>
          </div>
        )}
        {feed.map((item) =>
          item === "quiet" ? (
            <div key="quiet" className="lp-card lp-card--quiet">
              <div className="lp-tags">
                <span className="lp-tag lp-tag--ok">No finding</span>
              </div>
              <h4>Nothing wrong here.</h4>
              <p>
                Ido stays quiet. A reviewer people trust does not cry wolf: 15% false alarms on clean pull requests, against 70% for
                PR-Agent.
              </p>
            </div>
          ) : (
            <div key={item} className="lp-card">
              <div className="lp-stamp">
                VERIFIED<b>6 / 6</b>
              </div>
              <div className="lp-tags">
                <span className={`lp-tag lp-tag--${BUGS[item].sev}`}>{BUGS[item].label}</span>
                <span className="lp-tag">{BUGS[item].agent}</span>
              </div>
              <h4>{BUGS[item].title}</h4>
              <p>{BUGS[item].body}</p>
              <p className="lp-src">Found by {BUGS[item].src}</p>
              <div className="lp-gates">
                {BUGS[item].checks.map((c, k) => (
                  <span key={c} style={{ animationDelay: `${0.6 + k * 0.12}s` }}>
                    ✓ {c}
                  </span>
                ))}
              </div>
            </div>
          ),
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// hero + marquee

function Hero() {
  const words = [["Finds", "the", "bug."], ["Proves it."]];
  let n = 0;
  return (
    <header className="lp-hero lp-grid">
      <div className="lp-badge" aria-hidden="true">
        <svg viewBox="0 0 200 200">
          <defs>
            <path id="lp-circle" d="M100,100 m-74,0 a74,74 0 1,1 148,0 a74,74 0 1,1 -148,0" />
          </defs>
          <circle cx="100" cy="100" r="96" fill="#FFFCF0" stroke="#17140F" strokeWidth="5" />
          <text fontFamily="DM Mono" fontWeight="500" fontSize="15" fill="#17140F">
            <textPath href="#lp-circle" textLength="458" lengthAdjust="spacing">
              NEVER MERGES · A HUMAN DECIDES ·
            </textPath>
          </text>
        </svg>
        <div className="lp-badge-c">✓</div>
      </div>

      <h1 className="lp-disp lp-h1">
        {words.map((line, li) => (
          <span key={li}>
            {li > 0 && <br />}
            {line.map((w, wi) => {
              const delay = `${0.1 + n++ * 0.12}s`;
              const word = (
                <span className="lp-w">
                  <span style={{ animationDelay: delay }}>{w}</span>
                </span>
              );
              const last = li === 1;
              return (
                <span key={w}>
                  {wi > 0 && " "}
                  {last ? <span className="lp-mark">{word}</span> : word}
                </span>
              );
            })}
          </span>
        ))}
      </h1>
      <p className="lp-sub">
        Ido reviews every pull request with static analysis, specialist agents and a verification gate. It only speaks when it can
        prove it.
      </p>
      <div className="lp-cta">
        <a href={DASHBOARD_HREF} className="lp-btn">
          Open dashboard →
        </a>
        <a href={pageHref("benchmark")} className="lp-btn lp-btn--paper">
          See the benchmark
        </a>
      </div>
      <JumpTo />

      <SpotTheBug />
    </header>
  );
}

/** In-page sections, kept out of the main navbar: the navbar goes to pages, this row scrolls. */
export const JUMPS = [
  { id: "gate", label: "The gate" },
  { id: "results", label: "Results" },
  { id: "numbers", label: "What the numbers mean" },
  { id: "single-vs-multi", label: "Single vs multi" },
  { id: "compare", label: "Compared with others" },
];

function JumpTo() {
  return (
    <nav aria-label="On this page" className="lp-jump">
      <span aria-hidden="true">Jump to</span>
      {JUMPS.map((j) => (
        <a key={j.id} href={`#${j.id}`}>
          {j.label} ↓
        </a>
      ))}
    </nav>
  );
}

function Marquee() {
  const items: [string, string][] = [
    ["Finds the bug.", ""],
    ["+ verified", "lp-p"],
    ["Proves it.", ""],
    ["− refuted", "lp-m"],
    ["+ verified", "lp-p"],
    ["− refuted", "lp-m"],
    ["Human in charge.", ""],
    ["+ verified", "lp-p"],
  ];
  const row = [...items, ...items];
  return (
    <div className="lp-band" aria-hidden="true">
      <div className="lp-band-t">
        {[0, 1].map((k) =>
          row.map(([t, c], i) => (
            <span key={`${k}-${i}`} className={c}>
              {t}
            </span>
          )),
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// what Ido is (words light up as you scroll)

const WHAT =
  "Every pull request gets a second pair of eyes. Ido reads the change like a careful reviewer, double-checks everything it finds, and only speaks up when it can prove it. You make the final call.";
const KEY_WORDS = ["second", "double-checks", "prove", "call"];

function WhatIdoIs() {
  const ref = useRef<HTMLParagraphElement>(null);
  const [lit, setLit] = useState(0);
  const words = WHAT.split(" ");
  useScrollFrame(() => {
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const vh = window.innerHeight;
    const p = Math.min(Math.max((vh * 0.85 - r.top) / (r.height + vh * 0.35), 0), 1);
    setLit(Math.floor(p * (words.length + 2)));
  });
  return (
    <section className="lp-sec lp-scrub" style={{ background: "var(--cream)", borderBottom: "3px solid var(--ink)" }} aria-labelledby="what-title">
      <h2 id="what-title" className="lp-kick" style={{ marginBottom: 28 }}>
        What Ido is
      </h2>
      <p ref={ref}>
        {words.map((w, i) => (
          <span key={i}>
            <span className={`lp-wd${KEY_WORDS.some((k) => w.toLowerCase().startsWith(k)) ? " lp-key" : ""}${i < lit ? " lp-lit" : ""}`}>{w}</span>{" "}
          </span>
        ))}
      </p>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// the seven steps

const STEP_TILTS = ["-1.8deg", "1.4deg", "-1deg", "1.8deg", "-1.4deg", "1.2deg", "-1.8deg"];

function SevenSteps() {
  return (
    <section className="lp-sec" aria-labelledby="flow-title">
      <Kicker>How it works</Kicker>
      <Rv as="h2" className="lp-disp lp-h2" style={undefined}>
        <span id="flow-title">From pull request to decision in seven steps.</span>
      </Rv>
      <ol className="lp-steps">
        {FLOW.map((step, i) => (
          <Rv key={step.title} as="li" className={`lp-step${i === 4 ? " lp-step--gate" : ""}`} style={{ "--t": STEP_TILTS[i] } as CSSProperties}>
            <b>{String(i + 1).padStart(2, "0")}</b>
            <h3>{step.title}</h3>
            <p>{step.body}</p>
          </Rv>
        ))}
        <li className="lp-step lp-step--time">The whole review usually takes about a minute.</li>
      </ol>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// the gate (pinned while you scroll)

// Illustrative: one review's candidate findings. [what an agent suggested, why it was refuted or null if it survived]
const CANDIDATES: [string, string | null][] = [
  ["Variable name is too short", "not in changed lines"],
  ["Missing docstring", "style only, not grounded"],
  ["SQL built by string concat", null],
  ["Might be an N+1 query", "cannot quote the diff"],
  ["Consider an f-string", "style only"],
  ["Possible race condition", "no shared state shown"],
  ["Line is a bit long", "linter already covers it"],
  ["Off-by-one in loop bound", null],
  ["Magic number", "not in the diff"],
  ["Add type hints", "out of scope"],
  ["Rename helper function", "taste, not a bug"],
  ["Exception silently swallowed", null],
  ["Unused import", "not a changed line"],
  ["TODO left in code", "not introduced here"],
];

function GateStory() {
  const wrap = useRef<HTMLElement>(null);
  const [q, setQ] = useState(0);
  useScrollFrame(() => {
    const el = wrap.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const span = r.height - window.innerHeight;
    const gp = span > 0 ? Math.min(Math.max(-r.top / span, 0), 1) : 0;
    setQ(Math.floor(Math.min(Math.max((gp - 0.12) / 0.72, 0), 1) * CANDIDATES.length));
  });
  const dead = CANDIDATES.filter(([, why], i) => i < q && why !== null).length;
  const survivors = CANDIDATES.filter(([, why]) => why === null).length;
  return (
    <section id="gate" ref={wrap} className="lp-gatewrap" aria-labelledby="gate-title">
      <div className="lp-gate">
        <h2 id="gate-title" className="lp-disp">
          Fourteen ideas go in. <em>Only the proven ones</em> come out.
        </h2>
        <div className="lp-count">
          <div>
            <b>{CANDIDATES.length - dead}</b> candidate findings left
          </div>
          <div>{q >= CANDIDATES.length ? `${survivors} survived. Only these get posted.` : q > 0 ? "Checking each one against the diff…" : "Scroll to run the gate ↓"}</div>
        </div>
        <p className="lp-sr">
          In this example, agents suggest {CANDIDATES.length} findings. The gate keeps {survivors}: the SQL concatenation, the off-by-one loop and the swallowed
          exception. The rest are refuted, for example because they are not in the changed lines or cannot quote the diff.
        </p>
        <div className="lp-chips" aria-hidden="true">
          {CANDIDATES.map(([t, why], i) => {
            const done = i < q;
            const state = done ? (why === null ? " lp-live" : " lp-dead") : "";
            return (
              <div key={t} className={`lp-chip${state}`} style={{ "--rot": `${((i * 7) % 5) - 2}deg` } as CSSProperties}>
                <span>{t}</span>
                <small>{why ? `refuted · ${why}` : "verified · quotes the diff"}</small>
              </div>
            );
          })}
        </div>
        <p className="lp-fine">Illustrative example of one review. Real counts vary per pull request.</p>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// measured results

function Results() {
  const barsRef = useRef<HTMLDivElement>(null);
  const barsSeen = useInView(barsRef, 0.25);
  return (
    <section id="results" className="lp-sec lp-grid" aria-labelledby="results-title">
      <Kicker>Measured results</Kicker>
      <Rv as="h2" className="lp-disp lp-h2 lp-h2--long" style={undefined}>
        <span id="results-title">Ido beats PR-Agent on quality, with 4–6× fewer false alarms, and can run at 1/10th of a cent per review.</span>
      </Rv>
      <Rv as="p" className="lp-lede">
        Measured on 87 real bug fixes from 52 open-source projects, Nov 2026.{" "}
        <a className="lp-link" href={pageHref("benchmark")}>
          See the method and every number
        </a>
      </Rv>

      <div className="lp-sticks">
        <Rv className="lp-st" style={{ "--t": "-2.5deg" } as CSSProperties}>
          <div className="lp-st-v">
            <Count to={0.77} decimals={2} />
          </div>
          <div className="lp-st-k">F1, Ido multi-agent</div>
          <p>PR-Agent scored 0.66 on the same 87 pull requests.</p>
        </Rv>
        <Rv className="lp-st lp-st--g" style={{ "--t": "1.8deg" } as CSSProperties}>
          <div className="lp-st-v">
            <Count to={15} suffix="%" /> <small>vs 70%</small>
          </div>
          <div className="lp-st-k">False alarms</div>
          <p>Clean pull requests flagged: Ido multi-agent 15%, single agent 11%; PR-Agent 70%.</p>
        </Rv>
        <Rv className="lp-st lp-st--k" style={{ "--t": "-1.2deg" } as CSSProperties}>
          <div className="lp-st-v">
            <Count to={0.001} decimals={3} prefix="$" />
          </div>
          <div className="lp-st-k">Per review, single agent on Haiku</div>
          <p>F1 0.78 and 0.81 over two runs. On Sonnet, about $0.01.</p>
        </Rv>
        <Rv className="lp-st lp-st--w" style={{ "--t": "2.4deg" } as CSSProperties}>
          <div className="lp-st-v">
            <Count to={100} suffix="%" />
          </div>
          <div className="lp-st-k">Line grounding</div>
          <p>Every Ido comment pointed at the right lines. PR-Agent: 77%.</p>
        </Rv>
      </div>

      <div className="lp-bars">
        <Rv as="figure" className="lp-panel lp-panel-pad">
          <div ref={barsRef}>
            <figcaption className="lp-kick" style={{ marginBottom: 12 }}>
              F1 on 87 real pull requests
            </figcaption>
            <div role="list">
              {REAL_F1.map((r) => (
                <div key={r.name} className="lp-row" role="listitem">
                  <span style={{ fontWeight: r.ido ? 700 : 500 }}>{r.name}</span>
                  <span className={`lp-track${r.ido ? "" : " lp-track--muted"}`} aria-hidden="true">
                    <i style={{ "--w": barsSeen ? `${Math.max(r.value * 100, 1.5)}%` : "0%" } as CSSProperties} />
                  </span>
                  <span className="lp-v">{r.value.toFixed(2)}</span>
                </div>
              ))}
            </div>
            <p className="lp-cap">F1 balances finding bugs with not crying wolf; 1.00 is perfect. Static tools alone found none of these bugs.</p>
          </div>
        </Rv>
        <Rv className="lp-panel lp-panel-pad">
          <p className="lp-kick">Synthetic benchmark (45 hand-built cases)</p>
          <p style={{ marginTop: 12, fontSize: 16 }}>
            On Ido&apos;s own set of 37 planted bugs and 9 clean pull requests: F1 0.99 with a single agent and 0.95 with the multi-agent pipeline (every
            planted bug found), no false alarms, about $0.01 per review. Static analysis alone: F1 0.32. Planted bugs are easier than real ones, which is
            why the real-world test is the one to trust.
          </p>
        </Rv>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// what makes it different

const ICON_PROPS = { viewBox: "0 0 64 64", fill: "none", stroke: "#17140F", strokeWidth: 4, strokeLinecap: "round", strokeLinejoin: "round" } as const;

const DIFFERENT: { title: string; body: string; bg: string; tilt: string; icon: ReactNode }[] = [
  {
    title: "Static analysis first",
    body: "Semgrep and CodeQL run before any model. Their results are facts the agents must reason with, not guesses to ignore.",
    bg: "#FFDE3A",
    tilt: "-1.8deg",
    icon: (
      <svg {...ICON_PROPS} aria-hidden="true">
        <circle cx="27" cy="27" r="16" />
        <path d="M39 39l16 16M20 27h14M27 20v14" />
      </svg>
    ),
  },
  {
    title: "Specialist agents",
    body: "Security, logic and quality specialists each look for their own kind of bug, chosen per pull request by a triage step.",
    bg: "#FFFCF0",
    tilt: "1.6deg",
    icon: (
      <svg {...ICON_PROPS} aria-hidden="true">
        <rect x="12" y="18" width="40" height="32" rx="10" />
        <circle cx="24" cy="32" r="4" fill="#17140F" />
        <circle cx="40" cy="32" r="4" fill="#17140F" />
        <path d="M32 18V8M26 8h12" />
      </svg>
    ),
  },
  {
    title: "A verification gate",
    body: "Every finding must quote the diff and point at changed lines. A second model then tries to refute it. Unproven findings are never posted.",
    bg: "#C9F2DB",
    tilt: "-1deg",
    icon: (
      <svg {...ICON_PROPS} aria-hidden="true">
        <path d="M32 6l20 8v16c0 14-9 22-20 28C21 52 12 44 12 30V14z" />
        <path d="M22 32l8 8 14-16" />
      </svg>
    ),
  },
  {
    title: "A human in charge",
    body: "Ido comments; it never approves or merges. A reviewer resolves, dismisses or rejects each finding, with a reason.",
    bg: "#FFFCF0",
    tilt: "2deg",
    icon: (
      <svg {...ICON_PROPS} aria-hidden="true">
        <circle cx="32" cy="20" r="10" />
        <path d="M12 56c2-14 10-20 20-20s18 6 20 20" />
      </svg>
    ),
  },
  {
    title: "An audit trail",
    body: "Every webhook, review step and human decision is written to an append-only log that cannot be edited afterwards.",
    bg: "#FFDE3A",
    tilt: "-2deg",
    icon: (
      <svg {...ICON_PROPS} aria-hidden="true">
        <rect x="14" y="8" width="36" height="48" rx="6" />
        <path d="M22 20h20M22 30h20M22 40h12" />
      </svg>
    ),
  },
  {
    title: "Cost caps",
    body: "Hard limits per review, per day and per month. When a cap is reached, Ido falls back to static analysis and says so.",
    bg: "#FFD9D2",
    tilt: "1.4deg",
    icon: (
      <svg {...ICON_PROPS} aria-hidden="true">
        <circle cx="32" cy="32" r="22" />
        <path d="M38 24c-2-3-12-4-12 2 0 8 14 2 14 10 0 6-10 6-14 2M32 17v30" />
      </svg>
    ),
  },
];

function MadeOf() {
  return (
    <section id="parts" className="lp-sec lp-sec--cream" aria-labelledby="diff-title">
      <Kicker>What makes it different</Kicker>
      <Rv as="h2" className="lp-disp lp-h2" style={undefined}>
        <span id="diff-title">
          Reasoning you can check. <span style={{ color: "var(--r)" }}>A person in charge.</span>
        </span>
      </Rv>
      <ul className="lp-pg">
        {DIFFERENT.map((d, i) => (
          <Rv key={d.title} as="li" className="lp-pc" style={{ "--c": d.bg, "--t": d.tilt } as CSSProperties}>
            <span className="lp-no" aria-hidden="true">
              {String(i + 1).padStart(2, "0")}
            </span>
            {d.icon}
            <h3>{d.title}</h3>
            <p>{d.body}</p>
          </Rv>
        ))}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// how to start, team, footer

const STEPS = [
  { title: "Install the GitHub App", body: "Add Ido to the repositories you choose on GitHub. Nothing to install for developers." },
  { title: "Open a pull request", body: "Work as usual. Ido starts on its own when a pull request is opened or updated." },
  { title: "Read the review", body: "In about a minute, inline comments and a summary appear on the pull request." },
];


function GetStarted() {
  return (
    <section className="lp-sec lp-grid" aria-labelledby="start-title">
      <Kicker>How to start</Kicker>
      <Rv as="h2" className="lp-disp lp-h2" style={undefined}>
        <span id="start-title">Three steps. No new tool for developers.</span>
      </Rv>
      <ol className="lp-start">
        {STEPS.map((s, i) => (
          <Rv key={s.title} as="li" className="lp-step" style={{ "--t": STEP_TILTS[i] } as CSSProperties}>
            <b>{String(i + 1).padStart(2, "0")}</b>
            <h3>{s.title}</h3>
            <p>{s.body}</p>
          </Rv>
        ))}
      </ol>
      <div className="lp-actions">
        <a href={DASHBOARD_HREF} className="lp-btn">
          Open dashboard →
        </a>
        <a href={pageHref("how-it-works")} className="lp-btn lp-btn--paper">
          How Ido works
        </a>
      </div>
    </section>
  );
}

function Footer() {
  return (
    <footer className="lp-foot lp-grid">
      <h2 className="lp-disp" style={{ fontSize: "clamp(40px,6.4vw,108px)" }}>
        Read the diff.
        <br />
        Prove the <span className="lp-mark">finding.</span>
      </h2>
      <div className="lp-foot-row">
        <a href={DASHBOARD_HREF} className="lp-btn">
          Open dashboard →
        </a>
        <nav aria-label="Footer">
          <a href={pageHref("benchmark")}>Benchmark</a>
          <a href={pageHref("how-it-works")}>How it works</a>
          <a href={pageHref("concepts")}>Concepts</a>
          <a href={DASHBOARD_HREF}>Dashboard</a>
        </nav>
        <p className="lp-fine2" style={{ margin: 0 }}>
          Ido · Finds the bug. Proves it. · 2026. Ido comments; people decide.
        </p>
      </div>
    </footer>
  );
}

// ---------------------------------------------------------------------------------------------

export function Landing() {
  useLandingTheme();
  return (
    <div className="lp">
      <a className="lp-skip" href="#main">
        Skip to content
      </a>
      <SiteNav />
      <main id="main">
        <Hero />
        <Marquee />
        <WhatIdoIs />
        <SevenSteps />
        <GateStory />
        <Results />
        <NumbersExplained />
        <SingleVsMulti />
        <IndustryShort />
        <MadeOf />
        <TechStack />
        <GetStarted />
        <Closing />
      </main>
      <Footer />
    </div>
  );
}
