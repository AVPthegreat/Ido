import type { ReactNode } from "react";
import { INDUSTRY, INDUSTRY_NOTES, THIRD_PARTY, type Cell, type Source } from "../industry";
import { pageHref } from "../siteNav";

// The industry comparison: the full table on the Benchmark page, a short one on the landing page.
// Data and sources: src/industry.ts. Never estimate a competitor's number: a missing number is
// shown as "not published" (or "not measured").

export const SOURCE_LABEL: Record<Source, string> = {
  m: "Measured by us",
  p: "Published by vendor",
  v: "Vendor claim",
  t: "Third-party",
};

function Tag({ s }: { s: Source }) {
  return (
    <span className={`lp-src-tag lp-src-tag--${s}`} title={SOURCE_LABEL[s]}>
      {SOURCE_LABEL[s]}
    </span>
  );
}

function CellView({ c }: { c: Cell | null }) {
  if (!c) return <span className="lp-na">not published</span>;
  if (c.na) return <span className="lp-na">{c.text}</span>;
  const text: ReactNode = c.url ? (
    <a href={c.url} target="_blank" rel="noreferrer">
      {c.text}
    </a>
  ) : (
    c.text
  );
  return (
    <>
      {text}
      {c.src && <Tag s={c.src} />}
      {c.date && <span className="lp-na"> ({c.date})</span>}
    </>
  );
}

export function Legend() {
  return (
    <div className="lp-cmp-legend" aria-label="What the labels mean">
      <span>
        <Tag s="m" />
        we ran it ourselves
      </span>
      <span>
        <Tag s="p" />
        a fact on the vendor&apos;s own page (price, plan)
      </span>
      <span>
        <Tag s="v" />
        the vendor&apos;s own quality claim, not checked by us
      </span>
      <span>
        <Tag s="t" />
        someone else&apos;s benchmark or survey
      </span>
    </div>
  );
}

const COLS: { key: keyof (typeof INDUSTRY)[number]["cells"]; label: string; short?: boolean }[] = [
  { key: "caught", label: "Bugs caught", short: true },
  { key: "right", label: "Comments that are right", short: true },
  { key: "falseAlarms", label: "False alarms on clean PRs", short: true },
  { key: "claim", label: "Other published quality number", short: true },
  { key: "speed", label: "Time to review" },
  { key: "price", label: "Price", short: true },
  { key: "adoption", label: "Adoption" },
  { key: "hosting", label: "Where your code goes · who decides" },
];

function Table({ short = false }: { short?: boolean }) {
  const cols = short ? COLS.filter((c) => c.short) : COLS;
  return (
    <>
      <div className="lp-cmp-wrap" role="region" aria-label="Comparison table" tabIndex={0}>
        <table className={`lp-cmp${short ? "" : " lp-cmp--full"}`}>
          <thead>
            <tr>
              <th scope="col">Tool</th>
              {cols.map((c) => (
                <th key={c.key} scope="col">
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {INDUSTRY.map((t) => (
              <tr key={t.tool} className={t.ido ? "lp-cmp-ido" : undefined}>
                <th scope="row">{t.tool}</th>
                {cols.map((c) => (
                  <td key={c.key}>
                    <CellView c={t.cells[c.key]} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className={`lp-cmp-scroll-hint${short ? "" : " lp-cmp-scroll-hint--always"}`}>Scroll the table sideways to see every column.</p>
    </>
  );
}

/** Landing page: the short table and the one rule that makes it honest. */
export function IndustryShort() {
  return (
    <section id="compare" className="lp-sec" style={{ borderTop: "3px solid var(--ink)" }} aria-labelledby="compare-title">
      <p className="lp-kick">Compared with others</p>
      <h2 id="compare-title" className="lp-disp lp-h2">
        What we measured, and what vendors publish.
      </h2>
      <p className="lp-lede">
        We only put a number next to a competitor if we measured it ourselves or the vendor or a third party published it, with the source. Everything else
        says &quot;not published&quot;. We never estimate.
      </p>
      <Table short />
      <Legend />
      <p className="lp-lede" style={{ fontSize: 16 }}>
        <a className="lp-link" href={pageHref("benchmark")}>
          The full table, published benchmarks and every source are on the Benchmark page
        </a>
      </p>
    </section>
  );
}

/** Benchmark page: the full table, notes, and published third-party numbers. */
export function IndustryFull() {
  return (
    <section className="lp-industry mb-10" aria-labelledby="industry-title">
      <h2 id="industry-title" className="lp-disp" style={{ fontSize: "clamp(28px, 4vw, 44px)" }}>
        Ido and the industry
      </h2>
      <p className="mt-3 max-w-3xl">
        Ido, PR-Agent and CodeRabbit are measured by us on the real pull requests described above. For the other tools we show what the vendor or a third party
        has published, with the link and date. A blank is &quot;not published&quot;: we never estimate a competitor&apos;s number.
      </p>
      <Legend />
      <Table />
      <ul className="lp-cmp-notes">
        {INDUSTRY_NOTES.map((n, i) => (
          <li key={i}>{n}</li>
        ))}
      </ul>
      {THIRD_PARTY.length > 0 && (
        <>
          <h3 className="lp-h3" style={{ fontSize: 22, marginTop: 32 }}>
            Published numbers from the industry
          </h3>
          <ul className="lp-cmp-notes">
            {THIRD_PARTY.map((t) => (
              <li key={t.text}>
                {t.text} <Tag s={t.src} />{" "}
                <a href={t.url} target="_blank" rel="noreferrer">
                  {t.source}
                </a>
                {t.date && <span className="lp-na"> ({t.date})</span>}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
