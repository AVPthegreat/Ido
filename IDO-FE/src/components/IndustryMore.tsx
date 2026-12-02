// Three more comparisons for the landing page (founder msg 5472): cost per 1,000 reviews, speed to first
// comment, and a yes/no features table. Every figure has a source; nothing is estimated.
// Cost per 1,000 reviews = the per-review price on each vendor's page (read 2 Dec 2026) x 1,000. Seat-priced
// tools (CodeRabbit, Copilot, Graphite) charge per user, not per review, and are listed as such.

const REPORT = "https://github.com/AVPthegreat/Ido/blob/main/docs/report/FINAL_REPORT.md#85-real-world-evaluation-measured-13-nov-2026";
const H2H = "https://github.com/AVPthegreat/Ido/blob/main/docs/report/head_to_head.md";

type CostRow = { tool: string; cost: string; bar: number; ido?: boolean; url: string; src: string };
const COST: CostRow[] = [
  { tool: "Ido", cost: "$1–13", bar: 13, ido: true, url: REPORT, src: "Ido report (model cost)" },
  { tool: "Greptile", cost: "$1,000", bar: 1000, url: "https://www.greptile.com/pricing", src: "greptile.com" },
  { tool: "Cursor Bugbot", cost: "$1,000–1,500", bar: 1500, url: "https://cursor.com/bugbot", src: "cursor.com" },
  { tool: "Qodo Merge", cost: "~$1,550", bar: 1550, url: "https://www.qodo.ai/pricing/", src: "qodo.ai" },
];
const SEAT = "CodeRabbit ($24–90), GitHub Copilot ($10–39) and Graphite ($20–40) charge per developer per month, not per review.";

type Mark = "yes" | "no" | "paid";
type FeatRow = { tool: string; ido?: boolean; self: Mark; model: Mark; human: Mark; teach: Mark; platforms: string };
const FEATS: FeatRow[] = [
  { tool: "Ido", ido: true, self: "yes", model: "yes", human: "yes", teach: "yes", platforms: "GitHub" },
  { tool: "Qodo PR-Agent", self: "yes", model: "yes", human: "no", teach: "no", platforms: "GitHub, GitLab, Bitbucket, Azure, Gitea" },
  { tool: "CodeRabbit", self: "paid", model: "no", human: "no", teach: "no", platforms: "GitHub, GitLab, Bitbucket, Azure" },
  { tool: "Greptile", self: "paid", model: "no", human: "no", teach: "no", platforms: "GitHub, GitLab and more" },
  { tool: "GitHub Copilot", self: "no", model: "no", human: "no", teach: "no", platforms: "GitHub" },
  { tool: "Cursor Bugbot", self: "no", model: "no", human: "no", teach: "no", platforms: "GitHub and more" },
  { tool: "Graphite", self: "no", model: "no", human: "no", teach: "no", platforms: "GitHub" },
  { tool: "Gemini Code Assist", self: "no", model: "no", human: "no", teach: "no", platforms: "GitHub" },
];
const MARK: Record<Mark, string> = { yes: "Yes", no: "No", paid: "Enterprise only" };

export function IndustryMore() {
  const max = Math.max(...COST.map((c) => c.bar));
  return (
    <div className="lp-more">
      <h3 className="lp-h3 lp-more-h">Cost per 1,000 reviews</h3>
      <ul className="lp-cost" aria-label="Cost per 1,000 reviews">
        {COST.map((c) => (
          <li key={c.tool} className={c.ido ? "lp-cost-ido" : undefined}>
            <span className="lp-cost-tool">{c.tool}</span>
            <span className="lp-cost-bar" aria-hidden="true">
              <i style={{ width: `${Math.max((c.bar / max) * 100, 1.5)}%` }} />
            </span>
            <b className="lp-cost-val">{c.cost}</b>
            <a className="lp-cost-src" href={c.url} target="_blank" rel="noreferrer">
              {c.src}
            </a>
          </li>
        ))}
      </ul>
      <p className="lp-cmp-footer">
        About 100x cheaper per review. {SEAT} Vendor prices read 2 Dec 2026.
      </p>

      <h3 className="lp-h3 lp-more-h">Speed to the first comment</h3>
      <p className="lp-speed">
        <b>Ido: 30 seconds</b> (median, live on GitHub) · <b>CodeRabbit: 145 seconds</b> on the same pull requests in our side-by-side test ·{" "}
        Greptile reports about 2.5 minutes.{" "}
        <a className="lp-link" href={H2H} target="_blank" rel="noreferrer">
          Method
        </a>{" "}
        ·{" "}
        <a className="lp-link" href="https://www.greptile.com/blog/greptile-v5" target="_blank" rel="noreferrer">
          Greptile
        </a>
      </p>

      <h3 className="lp-h3 lp-more-h">What you get</h3>
      <div className="lp-cmp-wrap" role="region" aria-label="Features table" tabIndex={0}>
        <table className="lp-cmp lp-feat">
          <thead>
            <tr>
              <th scope="col">Tool</th>
              <th scope="col">Self-host on your servers</th>
              <th scope="col">Use any AI model</th>
              <th scope="col">A human signs off every finding</th>
              <th scope="col">Teaching mode for colleges</th>
              <th scope="col">Platforms</th>
            </tr>
          </thead>
          <tbody>
            {FEATS.map((f) => (
              <tr key={f.tool} className={f.ido ? "lp-cmp-ido" : undefined}>
                <th scope="row">{f.tool}</th>
                {(["self", "model", "human", "teach"] as const).map((k) => (
                  <td key={k} className={`lp-fmark lp-fmark--${f[k]}`}>
                    {MARK[f[k]]}
                  </td>
                ))}
                <td className="lp-feat-plat">{f.platforms}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="lp-cmp-footer">
        From each vendor&apos;s own product, pricing and security pages (read 13 Nov and 2 Dec 2026). &quot;A human signs off&quot;: Ido never approves or merges and
        records who accepted or dismissed each finding; the others offer auto-approve or have no per-finding sign-off. Ido&apos;s gap: GitHub only, for now.
      </p>
    </div>
  );
}
