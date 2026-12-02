import { BENCHMARKS, INDUSTRY, INDUSTRY_FOOTER, INDUSTRY_NOTES, type Cell } from "../industry";
import { pageHref } from "../siteNav";
import { IndustryMore } from "./IndustryMore";

// The industry comparison: the full table on the Benchmark page, a short one on the landing page.
// Data and sources: src/industry.ts. Cells hold plain numbers; each row links once to its source, and the
// Benchmark page lists every benchmark with its method. Never estimate a number: no public figure = em dash.

function CellView({ c }: { c: Cell | null }) {
  if (!c)
    return (
      <span className="lp-na" aria-label="no public figure">
        —
      </span>
    );
  return <>{c.text}</>;
}

const COLS: { key: keyof (typeof INDUSTRY)[number]["cells"]; label: string; short?: boolean }[] = [
  { key: "f1", label: "Overall score (F1)", short: true },
  { key: "caught", label: "Bugs caught", short: true },
  { key: "right", label: "Comments that were real bugs" },
  { key: "falseAlarms", label: "Wrong comments", short: true },
  { key: "price", label: "Price", short: true },
  { key: "other", label: "Other public numbers" },
  { key: "hosting", label: "Where your code goes · who decides" },
];

/** Sort key: the first number in the overall-score cell (77–79% -> 77). */
function score(t: (typeof INDUSTRY)[number]): number {
  return parseFloat(t.cells.f1?.text ?? "0") || 0;
}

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
              <th scope="col">Source</th>
            </tr>
          </thead>
          <tbody>
            {[...INDUSTRY].sort((a, b) => score(b) - score(a)).map((t) => (
              <tr key={t.tool} className={t.ido ? "lp-cmp-ido" : undefined}>
                <th scope="row">
                  {t.tool}
                  {t.note && <span className="lp-cmp-note">{t.note}</span>}
                </th>
                {cols.map((c) => (
                  <td key={c.key} className={c.key === "f1" ? "lp-cmp-score" : undefined}>
                    <CellView c={t.cells[c.key]} />
                  </td>
                ))}
                <td className="lp-cmp-src">
                  <a href={t.source.url} target="_blank" rel="noreferrer">
                    {t.source.label}
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="lp-cmp-footer">{INDUSTRY_FOOTER}</p>
      <p className={`lp-cmp-scroll-hint${short ? "" : " lp-cmp-scroll-hint--always"}`}>Scroll sideways to see every column.</p>
    </>
  );
}

/** Landing page: the short table and the one rule that makes it honest. */
export function IndustryShort() {
  return (
    <section id="compare" className="lp-sec" style={{ borderTop: "3px solid var(--ink)" }} aria-labelledby="compare-title">
      <p className="lp-kick">Compared with others</p>
      <h2 id="compare-title" className="lp-disp lp-h2">
        The overall score first, from public benchmarks.
      </h2>
      <p className="lp-lede">
        The overall score balances bugs caught against comments that are wrong. A reviewer that flags everything catches the most bugs and still scores
        low. Each row links to its source.
      </p>
      <Table short />
      <IndustryMore />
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
        Ido and PR-Agent come from Ido&apos;s report on the real pull requests described above. The other tools come from public benchmarks, mainly Martian&apos;s
        independent Code Review Bench. Each row links to its source; the benchmarks and their methods are listed below. We never estimate.
      </p>
      <Table />
      <ul className="lp-cmp-notes">
        {INDUSTRY_NOTES.map((n, i) => (
          <li key={i}>{n}</li>
        ))}
      </ul>
      {BENCHMARKS.length > 0 && (
        <>
          <h3 className="lp-h3" style={{ fontSize: 22, marginTop: 32 }}>
            The benchmarks behind the table
          </h3>
          <ul className="lp-cmp-notes">
            {BENCHMARKS.map((t) => (
              <li key={t.text}>
                {t.text}{" "}
                <a className="lp-link" href={t.url} target="_blank" rel="noreferrer">
                  {t.source}
                  {t.date ? ` · ${t.date}` : ""}
                </a>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
