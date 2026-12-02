// Landing page: the closing statement (founder msg 5480: "we are fast, we are cheap, we are Ido").
// Every line is backed by a measured or published number shown elsewhere on this page.
import { pageHref } from "../siteNav";

const LINES: { big: string; proof: string }[] = [
  { big: "We are fast.", proof: "First comment in 30 seconds. CodeRabbit took 145 on the same pull requests." },
  { big: "We are cheap.", proof: "About $1–13 per 1,000 reviews. Others charge $1,000 or more." },
  { big: "We are accurate.", proof: "Overall score 77%. The market leaders score 42–59% on public benchmarks." },
  { big: "We are quiet.", proof: "Only 10–17% of our comments are wrong. CodeRabbit: 67%." },
  { big: "We are yours.", proof: "Self-host it, bring any AI model. Your code never has to leave your servers." },
  { big: "You decide.", proof: "Ido never approves or merges. A person signs off every finding, on the record." },
];

export function Closing() {
  return (
    <section id="closing" className="lp-closing" aria-labelledby="closing-title">
      <ul className="lp-closing-list">
        {LINES.map((l) => (
          <li key={l.big}>
            <b>{l.big}</b>
            <span>{l.proof}</span>
          </li>
        ))}
      </ul>
      <h2 id="closing-title" className="lp-disp lp-closing-big">
        We are <mark>Ido</mark>.
      </h2>
      <p className="lp-closing-sub">Ido only speaks when it can prove the bug.</p>
      <div className="lp-actions">
        <a href="/dashboard" className="lp-btn">
          Open dashboard →
        </a>
        <a href={pageHref("benchmark")} className="lp-btn lp-btn--paper">
          See every number
        </a>
      </div>
    </section>
  );
}
