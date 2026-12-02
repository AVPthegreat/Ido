import { useState } from "react";
import { Check, Copy, FileCode2, ShieldAlert, Wallet } from "lucide-react";
import { Note, PageHeader } from "../components/ui";
import { href } from "../lib";

// Every key below is read by src/ido/repo_config.py (RepoConfig, parse_repo_config) and
// src/ido/teaching/config.py (TeachingConfig, parse_teaching); defaults and limits match the
// parser and docs/configuration.md. Server settings come from src/ido/core/config.py.

interface Option {
  key: string;
  type: string;
  def: string;
  what: string;
  limit?: string;
}

export const REPO_OPTIONS: Option[] = [
  {
    key: "enabled",
    type: "true / false",
    def: "true",
    what: "false: Ido skips this repository completely (recorded in the audit trail).",
  },
  {
    key: "include",
    type: "list of path patterns",
    def: "[] (every file)",
    what: 'Review only files that match these patterns, for example "src/**".',
  },
  {
    key: "exclude",
    type: "list of path patterns",
    def: "[]",
    what: "Never review files that match. Lockfiles and vendored files are always skipped anyway.",
  },
  {
    key: "severity_threshold",
    type: "critical, high, medium or low",
    def: "low",
    what: "Post only findings of this severity and above. Lower ones are stored but not posted.",
  },
  {
    key: "max_inline_comments",
    type: "whole number",
    def: "server setting (8)",
    what: "Most inline comments Ido posts in one review.",
    limit: "0 to 20",
  },
  {
    key: "skip_categories",
    type: "list of categories",
    def: "[]",
    what: "Categories you do not want: correctness, security, concurrency, performance, contract, tests, style. They are never posted, and the matching AI agent does not run, so it costs nothing.",
  },
  {
    key: "incremental",
    type: "true / false",
    def: "server setting (true)",
    what: "On a new push, review only what changed since the last review. false: review the whole pull request every time.",
  },
  {
    key: "rereview_max_per_hour",
    type: "whole number",
    def: "server setting (6)",
    what: "Most AI reviews of one pull request per hour, for reviews started by a push.",
    limit: "1 to 60; may only tighten the server limit",
  },
  {
    key: "rereview_max_usd_per_pr",
    type: "number (US dollars)",
    def: "server setting ($1.00)",
    what: "Most AI spend on one pull request, for reviews started by a push.",
    limit: "above 0, up to 1000; may only tighten the server limit",
  },
  {
    key: "repo_context",
    type: "true / false",
    def: "server setting (false)",
    what: "false: the AI sees only the change and the lines around it, never code from other files.",
    limit: "can only turn the server setting off, never on",
  },
  {
    key: "chunked_review",
    type: "true / false",
    def: "server setting (true)",
    what: "Big pull requests are reviewed in parts. false: big pull requests get static tools only.",
    limit: "can only turn the server setting off",
  },
  {
    key: "max_review_chunks",
    type: "whole number",
    def: "server setting (8)",
    what: "Most parts of a big pull request that get the AI review.",
    limit: "1 to 50; may only tighten the server limit",
  },
  {
    key: "mode",
    type: "review or teaching",
    def: "review",
    what: "teaching: comments explain and give a hint instead of the fix, for student pull requests. Uses the keys below.",
  },
];

export const TEACHING_OPTIONS: Option[] = [
  {
    key: "level",
    type: "beginner, intermediate or advanced",
    def: "intermediate",
    what: "How the explanation is written: beginner uses plain words, defines terms and asks a question; advanced is brief.",
  },
  {
    key: "reveal_fix_after",
    type: "hours, or never",
    def: "never",
    what: "Hours after a comment when a student with write access may ask for the full fix (/ido fix). never: only instructors can.",
    limit: "0 to 8760 hours",
  },
  {
    key: "instructors",
    type: "list of GitHub account ids or logins",
    def: "none",
    what: "Who may ask for the full fix at any time. Account ids are safest; a login is pinned to its account id at the first review.",
  },
  {
    key: "concepts_link_base",
    type: "https:// address",
    def: "Ido's concept glossary",
    what: 'Send "Learn more" links to your own course pages; the concept id is added to the end.',
    limit: "only read from the organisation's .github/.ido.yml",
  },
  {
    key: "batch",
    type: "short label",
    def: "none",
    what: "This repository's class or section, used by the faculty view filter.",
  },
  {
    key: "batches",
    type: "label: list of logins",
    def: "none",
    what: "For one shared class repository: which students belong to which section.",
  },
];

export const EXAMPLE_YML = `# .ido.yml  (repository root, default branch). Every key is optional.
enabled: true                  # false: Ido skips this repository entirely
include: ["src/**"]            # review only these paths; empty = every file
exclude: ["src/generated/**", "**/*.min.js"]
severity_threshold: medium     # post medium and above (critical, high, medium, low)
max_inline_comments: 5         # 0-20 inline comments per review (server default 8)
skip_categories: [style, tests]   # never posted, and those agents do not run
incremental: true              # on a push, review only what changed since the last review
rereview_max_per_hour: 4       # 1-60; may only tighten the server limit (6)
rereview_max_usd_per_pr: 0.50  # USD per pull request; may only tighten the server limit ($1.00)
repo_context: false            # never send code from outside the change to the AI
chunked_review: true           # big pull requests: review in parts (false = static tools only)
max_review_chunks: 4           # 1-50; may only tighten the server limit (8)

# Teaching mode, for student repositories (see the Teaching page).
# Safer in the organisation's .github/.ido.yml, which students cannot edit.
# mode: teaching
# level: beginner              # beginner | intermediate (default) | advanced
# reveal_fix_after: never      # or hours, e.g. 72
# instructors: ["id:4825513", prof-rao]
# batch: cse-2026-a
`;

/** Server-side limits an operator sets (environment variables); a repository cannot raise them. */
export const SERVER_CAPS: [string, string, string][] = [
  ["IDO_MAX_USD_PER_RUN", "$0.50", "Most one review may spend on AI."],
  ["IDO_MAX_TOKENS_PER_RUN", "250,000", "Most AI tokens (sent and received) for one review."],
  ["IDO_MAX_USD_PER_DAY", "$2.00", "Most AI spend per UTC day, all installations together."],
  ["IDO_MAX_USD_PER_MONTH", "$15.00", "Most AI spend per calendar month, all installations together."],
  ["IDO_MAX_USD_PER_INSTALLATION_DAY", "$1.00", "Most AI spend per day for one GitHub installation."],
  ["IDO_STATIC_ONLY", "false", "true: no AI at all; every review is static tools only (no API key needed)."],
  [
    "IDO_FULL_REVIEW_MAX_LINES / _FILES",
    "1,000 lines / 20 files",
    "A bigger pull request is reviewed in parts by the multi-agent pipeline; with chunked review off (or the single-agent pipeline) it gets static tools only.",
  ],
  ["IDO_MAX_REVIEW_CHUNKS", "8", "Most parts of a big pull request that get the AI review; the rest get static tools only."],
  ["IDO_PAUSED", "false", "true: a global stop switch; new review jobs are dropped."],
];

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
    window.setTimeout(() => setState("idle"), 2000);
  };
  return (
    <button type="button" className="btn-secondary" onClick={copy}>
      {state === "copied" ? <Check aria-hidden size={15} /> : <Copy aria-hidden size={15} />}
      <span aria-live="polite">
        {state === "copied" ? "Copied" : state === "failed" ? "Copy failed: select the text" : "Copy"}
      </span>
    </button>
  );
}

const TH = "px-4 py-3 font-medium";

function OptionTable({ rows, caption }: { rows: Option[]; caption: string }) {
  return (
    <div className="card overflow-x-auto">
      <table className="w-full min-w-[52rem] text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="border-b border-fg/10 text-[11px] uppercase tracking-[0.14em] text-fg/80">
          <tr>
            <th scope="col" className={TH}>
              Key
            </th>
            <th scope="col" className={TH}>
              Value
            </th>
            <th scope="col" className={TH}>
              Default
            </th>
            <th scope="col" className={TH}>
              What it does
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-fg/10">
          {rows.map((o) => (
            <tr key={o.key} className="align-top">
              <th scope="row" className="whitespace-nowrap px-4 py-3 font-mono text-[13px] font-medium text-fg">
                {o.key}
              </th>
              <td className="px-4 py-3 text-fg/85">{o.type}</td>
              <td className="px-4 py-3 font-mono text-[13px] text-fg/85">{o.def}</td>
              <td className="px-4 py-3 text-fg/85">
                {o.what}
                {o.limit && <span className="tag mt-1.5 block w-fit text-[11px]">Limit: {o.limit}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** What a repository owner can switch in `.ido.yml`, and the server limits behind it. */
export function Configuration() {
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Configuration"
        description={
          <>
            Each repository can tune Ido with one small file, <code>.ido.yml</code>. Every key is optional: no file
            means the defaults below.
          </>
        }
      />

      <section aria-labelledby="where" className="rise mb-10">
        <h2 id="where" className="sr-only">
          The rules of the file
        </h2>
        <div className="grid gap-3 md:grid-cols-3">
          <div className="card p-5">
            <FileCode2 aria-hidden size={20} className="text-fg/80" />
            <h3 className="mt-3 font-medium text-fg">Where it goes</h3>
            <p className="mt-1.5 text-sm leading-relaxed text-fg/80">
              At the root of the repository, on the <b>default branch</b> (usually <code>main</code>). Ido reads it at
              the start of every review, so a pull request cannot change the rules of its own review.
            </p>
          </div>
          <div className="card p-5">
            <ShieldAlert aria-hidden size={20} className="text-fg/80" />
            <h3 className="mt-3 font-medium text-fg">A mistake never breaks a review</h3>
            <p className="mt-1.5 text-sm leading-relaxed text-fg/80">
              A bad value falls back to its default and every other key still applies. Unknown keys are ignored. A
              file that is not valid YAML means all defaults. Each problem is written to the audit trail as{" "}
              <code>repo_config_issues</code>.
            </p>
          </div>
          <div className="card p-5">
            <Wallet aria-hidden size={20} className="text-fg/80" />
            <h3 className="mt-3 font-medium text-fg">It can tighten, not loosen</h3>
            <p className="mt-1.5 text-sm leading-relaxed text-fg/80">
              Limits in the file can only be stricter than the server's. The operator's spending caps always apply on
              top. If GitHub cannot be read, Ido uses the defaults (teaching mode keeps its last known settings).
            </p>
          </div>
        </div>
      </section>

      <section aria-labelledby="options" className="mb-10">
        <h2 id="options" className="mb-1 text-xl font-medium text-fg">
          Every option
        </h2>
        <p className="mb-4 max-w-3xl text-sm text-fg/80">
          "Server setting" means the value the operator chose for the whole Ido server; the value in brackets is its
          default.
        </p>
        <OptionTable rows={REPO_OPTIONS} caption="Repository options in .ido.yml" />
        <h3 className="mb-1 mt-8 text-lg font-medium text-fg">Teaching mode options</h3>
        <p className="mb-4 max-w-3xl text-sm text-fg/80">
          Read only with <code>mode: teaching</code>. When the organisation's <code>.github/.ido.yml</code> says{" "}
          <code>mode: teaching</code>, every teaching key comes from that file and a repository cannot switch it off.
          More on the{" "}
          <a className="link" href={href("/teaching")}>
            Teaching
          </a>{" "}
          page.
        </p>
        <OptionTable rows={TEACHING_OPTIONS} caption="Teaching mode options in .ido.yml" />
      </section>

      <section aria-labelledby="example" className="mb-10">
        <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 id="example" className="text-xl font-medium text-fg">
              A complete example
            </h2>
            <p className="mt-1 text-sm text-fg/80">
              Copy it, delete what you do not need, and commit it to the default branch.
            </p>
          </div>
          <CopyButton text={EXAMPLE_YML} />
        </div>
        <pre className="code" aria-label="Example .ido.yml">
          {EXAMPLE_YML}
        </pre>
      </section>

      <section aria-labelledby="caps" className="mb-10">
        <h2 id="caps" className="mb-1 text-xl font-medium text-fg">
          Server limits: why some reviews used static tools only
        </h2>
        <p className="mb-4 max-w-3xl text-sm leading-relaxed text-fg/80">
          These are set by whoever runs the Ido server, not in <code>.ido.yml</code>. When a spending cap is reached,
          the review does not fail: it falls back to the static tools (no AI), and the summary on the pull request says
          which limit was hit.
        </p>
        <div className="card overflow-x-auto">
          <table className="w-full min-w-[44rem] text-left text-sm">
            <caption className="sr-only">Server limits and their defaults</caption>
            <thead className="border-b border-fg/10 text-[11px] uppercase tracking-[0.14em] text-fg/80">
              <tr>
                <th scope="col" className={TH}>
                  Server setting
                </th>
                <th scope="col" className={TH}>
                  Default
                </th>
                <th scope="col" className={TH}>
                  What it does
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-fg/10">
              {SERVER_CAPS.map(([k, d, w]) => (
                <tr key={k} className="align-top">
                  <th scope="row" className="px-4 py-3 font-mono text-[13px] font-medium text-fg">
                    {k}
                  </th>
                  <td className="whitespace-nowrap px-4 py-3 font-mono text-[13px] text-fg/85">{d}</td>
                  <td className="px-4 py-3 text-fg/85">{w}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <Note title="Full reference">
        Every detail, including big pull requests and re-reviews on push, is in <code>docs/configuration.md</code> in
        the Ido repository. See also{" "}
        <a className="link" href={href("/how-it-works")}>
          How Ido works
        </a>
        .
      </Note>
    </>
  );
}
