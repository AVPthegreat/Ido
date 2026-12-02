// Small, dependency-free SVG/HTML charts for the analytics pages (Overview, Usage, Acceptance).
//
// Every chart: a plain-English aria-label summary, a tooltip on hover AND keyboard focus (arrow
// keys move it), a native <title> per mark, and a "Show as a table" fallback. Colours come from
// the app's theme tokens (--fg, --danger, --high, --warn, --info, --ok, --violet), never a new
// palette. The categorical sets below were checked with the dataviz validator on the cream
// surface (#fffcf0): severity and review modes pass CVD separation, the normal-vision floor and
// 3:1 contrast. "high" is the --high token lifted 35% toward the theme yellow, because the raw
// --high and --warn tokens are indistinguishable for deutan/protan readers.
import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

// ---- colours (theme tokens only) ------------------------------------------------------------

const HIGH_MARK = "color-mix(in oklab, var(--high) 65%, var(--y, #ffde3a))";

export const SEVERITY_COLOR: Record<string, string> = {
  critical: "var(--danger)",
  high: HIGH_MARK,
  medium: "var(--warn)",
  low: "var(--info)",
};

export const MODE_COLOR = {
  ai: "var(--ok)",
  staticOnlyBudget: HIGH_MARK,
  staticOnlyOversized: "var(--violet)",
  staticOnlyOther: "color-mix(in oklab, var(--fg) 38%, transparent)",
  skipped: "color-mix(in oklab, var(--fg) 16%, transparent)",
} as const;

export const INK = "var(--fg)";
const GRID = "color-mix(in oklab, var(--fg) 14%, transparent)";
const AXIS_TEXT = "color-mix(in oklab, var(--fg) 72%, transparent)";
const SURFACE = "var(--paper, #fffcf0)";

export interface Series {
  key: string;
  label: string;
  color: string;
  /** Text printed inside a fill of this colour should be light (dark fills). */
  dark?: boolean;
}

// ---- formatting ------------------------------------------------------------------------------

/** "2026-11-13" -> "13 Nov" (UTC, so the day never shifts with the viewer's time zone). */
export function shortDay(date: string): string {
  const t = new Date(`${date.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(t.getTime())) return date;
  return t.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
}

/** "2026-11-13" -> "13 Nov 2026". */
export function longDay(date: string | null | undefined): string {
  if (!date) return "";
  const t = new Date(`${date.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(t.getTime())) return date;
  return t.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

export const count = (n: number) => n.toLocaleString("en-US");

/** Dollars with enough digits that a one-cent review does not read as $0.00. */
export function money(v: number | null | undefined): string {
  if (v === null || v === undefined) return "n/a";
  if (v === 0) return "$0";
  if (Math.abs(v) < 0.1) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}

export function minutes(v: number | null | undefined): string {
  if (v === null || v === undefined) return "n/a";
  if (v < 1) return `${Math.round(v * 60)} s`;
  if (v < 90) return `${v < 10 ? v.toFixed(1) : Math.round(v)} min`;
  return `${(v / 60).toFixed(1)} h`;
}

export function share(part: number, whole: number): string {
  return whole > 0 ? `${Math.round((part / whole) * 100)}%` : "n/a";
}

/** A clean axis maximum (1, 2, 2.5, 5 x 10^n) at or above v. */
export function niceMax(v: number): number {
  if (!(v > 0)) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

// ---- the period picker shared by the analytics pages ----------------------------------------

export const PERIODS = [7, 30, 90] as const;

export function PeriodPicker({ days, onChange }: { days: number; onChange: (d: number) => void }) {
  return (
    <div role="group" aria-label="Period" className="flex items-center gap-1">
      <span className="eyebrow !mb-0 mr-1">Period</span>
      {PERIODS.map((w) => (
        <button
          key={w}
          type="button"
          aria-pressed={days === w}
          className={days === w ? "btn-secondary" : "btn-ghost"}
          onClick={() => onChange(w)}
        >
          {w} days
        </button>
      ))}
    </div>
  );
}

// ---- building blocks ---------------------------------------------------------------------------

/** A titled chart section: an eyebrow heading, a one-line explanation, then the chart card. */
export function ChartCard({
  id,
  title,
  explain,
  children,
  className = "",
}: {
  id: string;
  title: string;
  explain?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section aria-labelledby={id} className={`min-w-0 ${className}`}>
      <h2 id={id} className="eyebrow mb-1">
        {title}
      </h2>
      {explain && <p className="mb-3 text-sm text-fg/80">{explain}</p>}
      <div className="card p-4 sm:p-5">{children}</div>
    </section>
  );
}

export function Swatch({ color }: { color: string }) {
  return <span aria-hidden className="inline-block size-2.5 shrink-0 rounded-[3px]" style={{ background: color }} />;
}

export function Legend({ series }: { series: Series[] }) {
  if (series.length < 2) return null;
  return (
    <ul className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg/85">
      {series.map((s) => (
        <li key={s.key} className="inline-flex items-center gap-1.5">
          <Swatch color={s.color} />
          {s.label}
        </li>
      ))}
    </ul>
  );
}

/** "Show as a table": rendered only once opened, so the page DOM stays small. */
export function TableFallback({
  label = "Show as a table",
  head,
  rows,
}: {
  label?: string;
  head: string[];
  rows: (ReactNode | string | number)[][];
}) {
  const [open, setOpen] = useState(false);
  return (
    <details className="mt-3 text-sm" onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
      <summary className="cursor-pointer text-fg/85">{label}</summary>
      {open && (
        <div className="mt-2 max-h-80 overflow-auto">
          <table className="w-full text-left">
            <thead className="text-xs text-fg/80">
              <tr>
                {head.map((h, i) => (
                  <th key={h} className={`py-1 pr-3 font-normal ${i > 0 ? "text-right" : ""}`}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {rows.map((r, i) => (
                <tr key={i} className="border-t border-fg/10">
                  {r.map((c, j) => (
                    <td key={j} className={`py-1 pr-3 ${j > 0 ? "text-right" : ""}`}>
                      {c}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}

/** Container width, measured (falls back to `fallback` where ResizeObserver is missing, e.g. tests). */
function useWidth(fallback = 720) {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (el && el.clientWidth > 0) setW(el.clientWidth);
  }, []);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const cw = Math.round(entries[0]?.contentRect.width ?? 0);
      if (cw > 0) setW(cw);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

/** A bar with a 4px rounded data end and a square baseline end. */
function topRounded(x: number, y: number, w: number, h: number, r = 4): string {
  const rr = Math.max(0, Math.min(r, w / 2, h));
  return `M${x},${y + h}V${y + rr}Q${x},${y} ${x + rr},${y}H${x + w - rr}Q${x + w},${y} ${x + w},${y + rr}V${y + h}Z`;
}

function Tooltip({ leftPct, children }: { leftPct: number; children: ReactNode }) {
  const right = leftPct > 60;
  return (
    <div
      className="pointer-events-none absolute top-0 z-20 min-w-40 rounded-xl border-2 border-fg bg-[var(--paper,#fffcf0)] px-3 py-2 text-xs text-fg shadow-[3px_3px_0_var(--fg)]"
      style={right ? { right: `${100 - leftPct + 2}%` } : { left: `${leftPct + 2}%` }}
    >
      {children}
    </div>
  );
}

function TipRow({ color, label, value }: { color?: string; label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-4">
      <span className="inline-flex items-center gap-1.5">
        {color && <Swatch color={color} />}
        {label}
      </span>
      <span className="font-medium tabular-nums">{value}</span>
    </div>
  );
}

/** Arrow-key navigation over n items; Home/End jump; Escape clears. */
function useActive(n: number) {
  const [active, setActive] = useState<number | null>(null);
  const onKeyDown = (e: KeyboardEvent) => {
    if (n === 0) return;
    const cur = active ?? n - 1;
    let next: number | null = cur;
    if (e.key === "ArrowRight") next = Math.min(n - 1, cur + 1);
    else if (e.key === "ArrowLeft") next = Math.max(0, cur - 1);
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = n - 1;
    else if (e.key === "Escape") next = null;
    else return;
    e.preventDefault();
    setActive(next);
  };
  return { active, setActive, onKeyDown };
}

function xLabelIndexes(n: number, maxLabels: number): number[] {
  if (n <= maxLabels) return Array.from({ length: n }, (_, i) => i);
  const step = Math.ceil((n - 1) / (maxLabels - 1));
  const out: number[] = [];
  for (let i = 0; i < n; i += step) out.push(i);
  if (out[out.length - 1] !== n - 1) {
    if (n - 1 - out[out.length - 1] < step / 2) out.pop();
    out.push(n - 1);
  }
  return out;
}

// ---- columns (vertical bars, optionally stacked) --------------------------------------------------

export interface Column {
  /** A day ("2026-11-13") or any category label. */
  label: string;
  /** null = not recorded (drawn as nothing, said as "not tracked"), distinct from 0. */
  values: Record<string, number | null>;
}

export function Columns({
  data,
  series,
  summary,
  format = count,
  height = 180,
  dates = true,
  firstColumn = "Day",
  nullText = "not tracked",
}: {
  data: Column[];
  series: Series[];
  /** The aria-label: one or two sentences a screen reader user gets instead of the picture. */
  summary: string;
  format?: (n: number) => string;
  height?: number;
  dates?: boolean;
  firstColumn?: string;
  nullText?: string;
}) {
  const [ref, width] = useWidth();
  const { active, setActive, onKeyDown } = useActive(data.length);
  const n = data.length;
  const totals = data.map((d) => series.reduce((a, s) => a + (d.values[s.key] ?? 0), 0));
  const tracked = data.map((d) => series.some((s) => d.values[s.key] !== null && d.values[s.key] !== undefined));
  const max = niceMax(Math.max(0, ...totals));
  const padL = 44;
  const padR = 6;
  const padT = 8;
  const padB = 24;
  const plotW = Math.max(40, width - padL - padR);
  const plotH = height - padT - padB;
  const band = n > 0 ? plotW / n : plotW;
  const barW = Math.max(1, Math.min(24, band - 2));
  const y = (v: number) => padT + plotH - (v / max) * plotH;
  const ticks = [0, max / 2, max];
  const label = (d: Column) => (dates ? shortDay(d.label) : d.label);
  const maxLabels = Math.max(2, Math.floor(plotW / 64));
  const a = active !== null ? data[active] : null;

  return (
    <div>
      <Legend series={series} />
      <div
        ref={ref}
        className="relative outline-none focus-visible:ring-2 focus-visible:ring-fg focus-visible:ring-offset-2 rounded-md"
        tabIndex={0}
        role="group"
        aria-label={`${summary} Use the left and right arrow keys to read each ${dates ? "day" : "bar"}.`}
        onKeyDown={onKeyDown}
        onBlur={() => setActive(null)}
        onMouseLeave={() => setActive(null)}
      >
        <svg role="img" aria-label={summary} width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="block h-auto max-w-full overflow-visible">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={padL} x2={padL + plotW} y1={y(t)} y2={y(t)} style={{ stroke: GRID }} strokeWidth={1} />
              <text x={padL - 6} y={y(t)} dy="0.32em" textAnchor="end" fontSize={11} style={{ fill: AXIS_TEXT }}>
                {format(t)}
              </text>
            </g>
          ))}
          {active !== null && (
            <rect
              x={padL + active * band}
              y={padT}
              width={band}
              height={plotH}
              style={{ fill: "color-mix(in oklab, var(--fg) 7%, transparent)" }}
            />
          )}
          {data.map((d, i) => {
            const x = padL + i * band + (band - barW) / 2;
            let cum = 0;
            const segs = series
              .map((s) => ({ s, v: d.values[s.key] ?? 0 }))
              .filter((p) => p.v > 0);
            return (
              <g key={d.label}>
                {segs.map((p, j) => {
                  const h = (p.v / max) * plotH;
                  const top = padT + plotH - cum - h;
                  cum += h;
                  const gap = j > 0 ? 2 : 0; // surface gap between stacked segments
                  const hh = Math.max(0, h - gap);
                  const isTop = j === segs.length - 1;
                  return isTop ? (
                    <path key={p.s.key} d={topRounded(x, top, barW, Math.max(hh, 1))} style={{ fill: p.s.color }} />
                  ) : (
                    <rect key={p.s.key} x={x} y={top} width={barW} height={hh} style={{ fill: p.s.color }} />
                  );
                })}
                <rect
                  x={padL + i * band}
                  y={padT}
                  width={band}
                  height={plotH + padB}
                  fill="transparent"
                  onMouseEnter={() => setActive(i)}
                >
                  <title>
                    {`${label(d)}: ${
                      tracked[i]
                        ? series.map((s) => `${s.label} ${format(d.values[s.key] ?? 0)}`).join(", ")
                        : nullText
                    }`}
                  </title>
                </rect>
              </g>
            );
          })}
          <line x1={padL} x2={padL + plotW} y1={padT + plotH} y2={padT + plotH} style={{ stroke: AXIS_TEXT }} strokeWidth={1} />
          {xLabelIndexes(n, maxLabels).map((i) => (
            <text
              key={i}
              x={padL + i * band + band / 2}
              y={height - 6}
              textAnchor={i === 0 && n > 1 ? "start" : i === n - 1 && n > 1 ? "end" : "middle"}
              fontSize={11}
              style={{ fill: AXIS_TEXT }}
            >
              {label(data[i])}
            </text>
          ))}
        </svg>
        {a && active !== null && (
          <Tooltip leftPct={((padL + (active + 0.5) * band) / width) * 100}>
            <p className="mb-1 font-semibold">{dates ? longDay(a.label) : a.label}</p>
            {tracked[active] ? (
              <>
                {series.map((s) => (
                  <TipRow key={s.key} color={series.length > 1 ? s.color : undefined} label={s.label} value={format(a.values[s.key] ?? 0)} />
                ))}
                {series.length > 1 && <TipRow label="Total" value={format(totals[active])} />}
              </>
            ) : (
              <p className="text-fg/80">{nullText}</p>
            )}
          </Tooltip>
        )}
      </div>
      <TableFallback
        head={[firstColumn, ...series.map((s) => s.label), ...(series.length > 1 ? ["Total"] : [])]}
        rows={data.map((d, i) => [
          dates ? d.label : d.label,
          ...series.map((s) => (d.values[s.key] === null ? nullText : format(d.values[s.key] ?? 0))),
          ...(series.length > 1 ? [tracked[i] ? format(totals[i]) : nullText] : []),
        ])}
      />
    </div>
  );
}

// ---- a simple line (one series, gaps where there is no value) ------------------------------------

export function Line({
  data,
  label: seriesLabel,
  summary,
  format = count,
  height = 160,
  color = INK,
  nullText = "no data",
}: {
  data: { label: string; value: number | null }[];
  label: string;
  summary: string;
  format?: (n: number) => string;
  height?: number;
  color?: string;
  nullText?: string;
}) {
  const [ref, width] = useWidth();
  const { active, setActive, onKeyDown } = useActive(data.length);
  const n = data.length;
  const vals = data.map((d) => d.value).filter((v): v is number => v !== null);
  const max = niceMax(Math.max(0, ...vals));
  const padL = 52;
  const padR = 10;
  const padT = 10;
  const padB = 24;
  const plotW = Math.max(40, width - padL - padR);
  const plotH = height - padT - padB;
  const band = n > 0 ? plotW / n : plotW;
  const x = (i: number) => padL + (i + 0.5) * band;
  const y = (v: number) => padT + plotH - (v / max) * plotH;
  const ticks = [0, max / 2, max];
  // one path per run of consecutive values: a missing day breaks the line instead of faking a slope
  let d = "";
  let pen = false;
  data.forEach((p, i) => {
    if (p.value === null) {
      pen = false;
      return;
    }
    d += `${pen ? "L" : "M"}${x(i)},${y(p.value)}`;
    pen = true;
  });
  const maxLabels = Math.max(2, Math.floor(plotW / 64));
  const a = active !== null ? data[active] : null;
  return (
    <div>
      <div
        ref={ref}
        className="relative rounded-md outline-none focus-visible:ring-2 focus-visible:ring-fg focus-visible:ring-offset-2"
        tabIndex={0}
        role="group"
        aria-label={`${summary} Use the left and right arrow keys to read each day.`}
        onKeyDown={onKeyDown}
        onBlur={() => setActive(null)}
        onMouseLeave={() => setActive(null)}
      >
        <svg role="img" aria-label={summary} width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="block h-auto max-w-full overflow-visible">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={padL} x2={padL + plotW} y1={y(t)} y2={y(t)} style={{ stroke: GRID }} strokeWidth={1} />
              <text x={padL - 6} y={y(t)} dy="0.32em" textAnchor="end" fontSize={11} style={{ fill: AXIS_TEXT }}>
                {format(t)}
              </text>
            </g>
          ))}
          {active !== null && (
            <line x1={x(active)} x2={x(active)} y1={padT} y2={padT + plotH} style={{ stroke: AXIS_TEXT }} strokeWidth={1} />
          )}
          <path d={d} fill="none" style={{ stroke: color }} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          {data.map((p, i) =>
            p.value === null ? null : (
              <circle
                key={p.label}
                cx={x(i)}
                cy={y(p.value)}
                r={active === i ? 5 : 4}
                style={{ fill: color, stroke: SURFACE }}
                strokeWidth={2}
              />
            ),
          )}
          {data.map((p, i) => (
            <rect key={p.label} x={padL + i * band} y={padT} width={band} height={plotH + padB} fill="transparent" onMouseEnter={() => setActive(i)}>
              <title>{`${shortDay(p.label)}: ${p.value === null ? nullText : format(p.value)}`}</title>
            </rect>
          ))}
          <line x1={padL} x2={padL + plotW} y1={padT + plotH} y2={padT + plotH} style={{ stroke: AXIS_TEXT }} strokeWidth={1} />
          {xLabelIndexes(n, maxLabels).map((i) => (
            <text
              key={i}
              x={x(i)}
              y={height - 6}
              textAnchor={i === 0 && n > 1 ? "start" : i === n - 1 && n > 1 ? "end" : "middle"}
              fontSize={11}
              style={{ fill: AXIS_TEXT }}
            >
              {shortDay(data[i].label)}
            </text>
          ))}
        </svg>
        {a && active !== null && (
          <Tooltip leftPct={(x(active) / width) * 100}>
            <p className="mb-1 font-semibold">{longDay(a.label)}</p>
            <TipRow label={seriesLabel} value={a.value === null ? nullText : format(a.value)} />
          </Tooltip>
        )}
      </div>
      <TableFallback head={["Day", seriesLabel]} rows={data.map((p) => [p.label, p.value === null ? nullText : format(p.value)])} />
    </div>
  );
}

// ---- horizontal bars (ranked categories, optionally stacked, rows may link) -----------------------

export interface HRow {
  key: string;
  label: string;
  href?: string;
  /** Extra text under the label (e.g. "12 PRs"). */
  sub?: string;
  values: Record<string, number>;
  /** Printed at the bar's tip; defaults to the formatted total. */
  tip?: string;
}

export function HBars({
  rows,
  series,
  summary,
  format = count,
  firstColumn = "Name",
  mono = false,
  legend = true,
  valueLabel = "Total",
}: {
  rows: HRow[];
  series: Series[];
  summary: string;
  format?: (n: number) => string;
  firstColumn?: string;
  mono?: boolean;
  /** Off when each row is one series already named by its label (e.g. severity rows). */
  legend?: boolean;
  /** Table column header for the value when the rows are not split into series. */
  valueLabel?: string;
}) {
  const totals = rows.map((r) => series.reduce((a, s) => a + (r.values[s.key] ?? 0), 0));
  const max = Math.max(0, ...totals) || 1;
  return (
    <div>
      {legend && <Legend series={series} />}
      <ul aria-label={summary} className="space-y-2.5">
        {rows.map((r, i) => {
          const parts = series.filter((s) => (r.values[s.key] ?? 0) > 0);
          const detail = series.map((s) => `${s.label} ${format(r.values[s.key] ?? 0)}`).join(", ");
          return (
            <li key={r.key} className="grid grid-cols-[minmax(0,11rem)_1fr] items-center gap-3 text-sm sm:grid-cols-[minmax(0,15rem)_1fr]">
              <span className="min-w-0">
                {r.href ? (
                  <a href={r.href} className={`link block truncate ${mono ? "font-mono text-[13px]" : ""}`} title={r.label}>
                    {r.label}
                  </a>
                ) : (
                  <span className={`block truncate text-fg ${mono ? "font-mono text-[13px]" : ""}`} title={r.label}>
                    {r.label}
                  </span>
                )}
                {r.sub && <span className="block truncate text-xs text-fg/75">{r.sub}</span>}
              </span>
              <span className="flex min-w-0 items-center gap-2" title={`${r.label}: ${detail}`}>
                <span className="flex h-3.5 min-w-0 gap-[2px]" style={{ width: `${(totals[i] / max) * 85}%` }}>
                  {parts.map((s, j) => (
                    <span
                      key={s.key}
                      className={`block h-full ${j === parts.length - 1 ? "rounded-r-[4px]" : ""}`}
                      style={{ background: s.color, flexGrow: r.values[s.key], flexBasis: 0, minWidth: 2 }}
                    />
                  ))}
                </span>
                <span className="shrink-0 text-xs font-medium tabular-nums text-fg">{r.tip ?? format(totals[i])}</span>
                {series.length > 1 && legend && <span className="sr-only">({detail})</span>}
              </span>
            </li>
          );
        })}
      </ul>
      {legend && series.length > 1 ? (
        <TableFallback
          head={[firstColumn, ...series.map((s) => s.label), "Total"]}
          rows={rows.map((r, i) => [r.label, ...series.map((s) => format(r.values[s.key] ?? 0)), format(totals[i])])}
        />
      ) : (
        <TableFallback head={[firstColumn, valueLabel]} rows={rows.map((r, i) => [r.label, r.tip ?? format(totals[i])])} />
      )}
    </div>
  );
}

// ---- one whole split into parts (the tall segmented bar) -----------------------------------------

export function SegmentedBar({
  parts,
  summary,
}: {
  parts: (Series & { value: number })[];
  summary: string;
}) {
  const id = useId();
  const total = parts.reduce((a, p) => a + p.value, 0);
  const shown = parts.filter((p) => p.value > 0);
  if (total === 0) return null;
  return (
    <div>
      <div role="img" aria-label={summary} aria-describedby={id} className="flex h-7 gap-[2px]">
        {shown.map((p) => {
          const frac = p.value / total;
          return (
            <span
              key={p.key}
              title={`${p.label}: ${count(p.value)} (${share(p.value, total)})`}
              className="flex h-full items-center overflow-hidden rounded-[4px] px-1.5 text-[11px] font-semibold tabular-nums"
              style={{ background: p.color, flexGrow: p.value, flexBasis: 0, minWidth: 3, color: p.dark ? "#fffcf0" : "var(--fg)" }}
            >
              {frac >= 0.08 ? share(p.value, total) : ""}
            </span>
          );
        })}
      </div>
      <ul id={id} className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg/85">
        {parts.map((p) => (
          <li key={p.key} className="inline-flex items-center gap-1.5">
            <Swatch color={p.color} />
            {p.label} <span className="font-medium tabular-nums text-fg">{count(p.value)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
