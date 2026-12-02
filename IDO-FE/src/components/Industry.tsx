import { BENCHMARKS, INDUSTRY, INDUSTRY_FOOTER, INDUSTRY_NOTES, type Cell, type Origin } from "../industry";
import { pageHref } from "../siteNav";

// The industry comparison: the full table on the Benchmark page, a short one on the landing page.
// Data and sources: src/industry.ts. Every number has a small source chip (origin, source, date) that
// links to the page it was copied from. Never estimate a number: a cell with no public figure is an em dash.

export const ORIGIN_LABEL: Record<Origin, string> = {
  i: "independent",
  b: "vendor benchmark",
  c: "vendor claim",
  p: "vendor page",
};
const ORIGIN_CLASS: Record<Origin, string> = { i: "t", b: "p", c: "v", p: "p" };

function Chip({ c }: { c: Cell }) {
  if (!c.origin) return null;
  const label = [ORIGIN_LABEL[c.origin], c.src, c.date].filter(Boolean).join(" · ");
  const cls = `lp-src-tag lp-src-tag--${ORIGIN_CLASS[c.origin]}`;
  return c.url ? (
    <a className={cls} href={c.url} target="_blank" rel="noreferrer" title={`Source: ${label}`}>
      {label}
    </a>
  ) : (
    <span className={cls}>{label}</span>
  );
}

function CellView({ c }: { c: Cell | null }) {
  if (!c)
    return (
      <span className="lp-na" aria-label="no public figure">
        —
      </span>
    );
  return (
    <>
      {c.text}
      <Chip c={c} />
    </>
  );
}

export function Legend() {
  return (
    <div className="lp-cmp-legend" aria-label="What the source chips mean">
      <span>
        <span className={`lp-src-tag lp-src-tag--${ORIGIN_CLASS.i}`}>{ORIGIN_LABEL.i}</span>
        run by someone who does not sell the tool
      </span>
      <span>
        <span className={`lp-src-tag lp-src-tag--${ORIGIN_CLASS.b}`}>{ORIGIN_LABEL.b}</span>
        a benchmark run by a company that sells a reviewer (Ido&apos;s report included)
      </span>
      <span>
        <span className={`lp-src-tag lp-src-tag--${ORIGIN_CLASS.c}`}>{ORIGIN_LABEL.c}</span>
        a vendor&apos;s own number about its own product
      </span>
      <span>
        <span className={`lp-src-tag lp-src-tag--${ORIGIN_CLASS.p}`}>{ORIGIN_LABEL.p}</span>
        price or plan on the vendor&apos;s own page
      </span>
    </div>
  );
}

const COLS: { key: keyof (typeof INDUSTRY)[number]["cells"]; label: string; short?: boolean }[] = [
  { key: "f1", label: "Overall (F1)", short: true },
  { key: "caught", label: "Bugs caught (recall)", short: true },
  { key: "right", label: "Comments that are right (precision)", short: true },
  { key: "falseAlarms", label: "False alarms / noise", short: true },
  { key: "price", label: "Price", short: true },
  { key: "other", label: "Other public numbers" },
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
                <th scope="row">
                  {t.tool}
                  {t.note && <span className="lp-cmp-note">{t.note}</span>}
                </th>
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
      <p className="lp-cmp-footer">{INDUSTRY_FOOTER}</p>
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
        The overall score first, from public benchmarks.
      </h2>
      <p className="lp-lede">
        F1 balances bugs caught against comments that are wrong. A reviewer that flags everything catches the most bugs and still scores low. Every number
        links to the page it came from; we never estimate.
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
        Ido and PR-Agent come from Ido&apos;s report on the real pull requests described above. The other tools come from public benchmarks, mainly Martian&apos;s
        independent Code Review Bench. Every number has a chip with its origin, source and date; an em dash means no public figure was found. We never estimate.
      </p>
      <Legend />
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
                {t.text} <Chip c={{ text: t.text, origin: t.origin, src: t.source, url: t.url, date: t.date }} />
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
