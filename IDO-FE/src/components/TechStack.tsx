// Landing page: the tech stack, each with its logo and what Ido uses it for (founder msg 5473).
// Logos: simple-icons (CC0), rendered inline, so nothing loads from another site. Source of truth for the
// stack: the README's "Tech stack" table.
import {
  siAnthropic,
  siCaddy,
  siDocker,
  siFastapi,
  siGithub,
  siPostgresql,
  siPython,
  siReact,
  siRedis,
  siSqlalchemy,
  siTailwindcss,
  siTypescript,
  siVercel,
  siVite,
  siPytest,
  siUv,
  type SimpleIcon,
} from "simple-icons";

type Item = { icon: SimpleIcon | null; name: string; use: string; mono?: string };
type Group = { title: string; items: Item[] };

const GROUPS: Group[] = [
  {
    title: "AI and review",
    items: [
      { icon: siAnthropic, name: "Claude (Anthropic)", use: "The reviewer models: Sonnet for security and the verifier, Haiku for triage, logic and quality" },
      { icon: null, mono: "LL", name: "LiteLLM", use: "One interface to any AI provider, so a team can bring its own model" },
      { icon: null, mono: "SG", name: "Semgrep + CodeQL", use: "Rule-based static checks that run beside the AI and back up its findings" },
      { icon: siGithub, name: "GitHub App", use: "Receives pull-request webhooks and posts inline comments and the summary" },
    ],
  },
  {
    title: "Backend",
    items: [
      { icon: siPython, name: "Python 3.12", use: "The whole review pipeline: diff, context, agents, the gate, posting" },
      { icon: siFastapi, name: "FastAPI", use: "The API: GitHub webhooks in, dashboard data out, API keys and roles" },
      { icon: siRedis, name: "Redis + RQ", use: "The job queue: reviews run in background workers, so a slow AI call never blocks" },
      { icon: siPostgresql, name: "PostgreSQL", use: "Reviews, findings, decisions and the append-only audit trail" },
      { icon: siSqlalchemy, name: "SQLAlchemy + Alembic", use: "Database models and versioned migrations" },
    ],
  },
  {
    title: "Dashboard",
    items: [
      { icon: siReact, name: "React 19", use: "The dashboard and this site" },
      { icon: siTypescript, name: "TypeScript", use: "Typed end to end against the API" },
      { icon: siVite, name: "Vite", use: "Fast builds and local development" },
      { icon: siTailwindcss, name: "Tailwind CSS", use: "Styling" },
      { icon: siVercel, name: "Vercel", use: "Hosts the dashboard on a global CDN" },
    ],
  },
  {
    title: "Running it",
    items: [
      { icon: siDocker, name: "Docker Compose", use: "API, workers, database and queue as containers: self-host anywhere" },
      { icon: siCaddy, name: "Caddy", use: "The front door: automatic HTTPS" },
      { icon: siUv, name: "uv", use: "Locked Python dependencies, reproducible builds" },
      { icon: siPytest, name: "pytest, ruff, mypy", use: "Tests, lint and strict type checks on every change (GitHub Actions)" },
    ],
  },
];

function Logo({ it }: { it: Item }) {
  if (!it.icon)
    return (
      <span className="lp-stack-logo lp-stack-logo--mono" aria-hidden="true">
        {it.mono}
      </span>
    );
  return (
    <svg className="lp-stack-logo" viewBox="0 0 24 24" role="img" aria-hidden="true" fill={`#${it.icon.hex}`}>
      <path d={it.icon.path} />
    </svg>
  );
}

export function TechStack() {
  return (
    <section id="stack" className="lp-sec" style={{ borderTop: "3px solid var(--ink)" }} aria-labelledby="stack-title">
      <p className="lp-kick">Under the hood</p>
      <h2 id="stack-title" className="lp-disp lp-h2">
        The tech stack.
      </h2>
      <p className="lp-lede">What Ido is built with, and what each part does.</p>
      <div className="lp-stack">
        {GROUPS.map((g) => (
          <div key={g.title} className="lp-stack-group">
            <h3 className="lp-stack-h">{g.title}</h3>
            <ul>
              {g.items.map((it) => (
                <li key={it.name}>
                  <Logo it={it} />
                  <div>
                    <b>{it.name}</b>
                    <span>{it.use}</span>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </section>
  );
}
