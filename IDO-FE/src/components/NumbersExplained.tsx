import type { ReactNode } from "react";

// "What these numbers mean" and "Single or multi-agent?" on the landing page: every measured term in
// plain words a non-engineer can say on stage. Sources (all measured 13 Nov 2026):
//   real_v1, 87 PRs: docs/report/real_world.md, eval/results/real/results.md
//   bench_v1, 45 cases: docs/report/FINAL_REPORT.md section 8.3
// Change a number here only together with those reports.

const Hl = ({ children }: { children: ReactNode }) => <mark className="lp-hl">{children}</mark>;

type Term = { term: string; says: string; body: ReactNode };

const METRICS: Term[] = [
  {
    term: "Recall",
    says: "Bugs caught",
    body: (
      <>
        Of the 60 known bugs, how many the reviewer pointed at. <Hl>Ido: 70–73%.</Hl> PR-Agent: 93%, because it comments on almost everything.
      </>
    ),
  },
  {
    term: "Precision",
    says: "Comments that are right",
    body: (
      <>
        Of the comments posted, how many point at a real bug. <Hl>Ido: 83–90%.</Hl> PR-Agent: 51%, so about every second comment is noise.
      </>
    ),
  },
  {
    term: "F1",
    says: "One score for both",
    body: (
      <>
        Combines bugs caught and comments that are right into one number. 1.00 is perfect; our target is 0.75. <Hl>Ido: 0.76–0.81.</Hl> PR-Agent: 0.66.
      </>
    ),
  },
  {
    term: "False alarms on clean PRs",
    says: "Crying wolf",
    body: (
      <>
        Of the 27 pull requests with no known bug, how many got any comment at all. Lower is better. <Hl>Ido: 4–15%. PR-Agent: 70%.</Hl>
      </>
    ),
  },
  {
    term: "Grounding",
    says: "Points at the right lines",
    body: (
      <>
        Does the comment sit on the lines of code it talks about. <Hl>Ido: 100% of comments.</Hl> PR-Agent: 77%.
      </>
    ),
  },
  {
    term: "P50 latency",
    says: "Typical wait",
    body: (
      <>
        The middle review time: half of the reviews are faster, half slower. <Hl>Single agent 10–12 s, multi-agent 19 s</Hl> in our test harness. Live on GitHub,
        Ido&apos;s first comment came in 30 s (median).
      </>
    ),
  },
  {
    term: "Cost per PR",
    says: "What one review costs",
    body: (
      <>
        What the AI model calls for one review cost at list prices (the server is extra). <Hl>Single agent on Haiku: $0.001</Hl>, a tenth of a cent. On Sonnet: $0.010.
        Multi-agent: $0.013.
      </>
    ),
  },
];

const SETUPS: Term[] = [
  {
    term: "Single agent",
    says: "One reviewer",
    body: "One AI reviewer reads the change. Then the gate checks every finding: it must quote the changed code, or it is dropped.",
  },
  {
    term: "Multi-agent",
    says: "A small team",
    body: "A triage step picks specialists (security, logic, quality). An AI verifier then tries to disprove each finding, and a judge merges what is left. Same gate.",
  },
  {
    term: "Sonnet and Haiku",
    says: "Two AI models",
    body: "Two Claude models from Anthropic. Sonnet is the larger one; Haiku is smaller and about ten times cheaper per review. On these tests they scored the same.",
  },
  {
    term: "PR-Agent",
    says: "The comparison",
    body: "A popular open-source AI reviewer by Qodo. We ran it ourselves on the same 87 pull requests with the same model (Sonnet), so the comparison is fair.",
  },
  {
    term: "Static analysis",
    says: "Rules, no AI",
    body: "A rule-based scanner (Semgrep) that looks for known bad patterns. It found none of the 60 real bugs here, and raised no false alarms either.",
  },
];

function TermList({ items }: { items: Term[] }) {
  return (
    <dl className="lp-terms">
      {items.map((t) => (
        <div key={t.term} className="lp-term">
          <dt>
            <b>{t.term}</b>
            <span>{t.says}</span>
          </dt>
          <dd>{t.body}</dd>
        </div>
      ))}
    </dl>
  );
}

export function NumbersExplained() {
  return (
    <section id="numbers" className="lp-sec lp-sec--cream" aria-labelledby="numbers-title">
      <p className="lp-kick">What these numbers mean</p>
      <h2 id="numbers-title" className="lp-disp lp-h2">
        In plain words.
      </h2>
      <div className="lp-testset">
        <p>
          <b>The test:</b> <Hl>87 real pull requests from 52 open-source projects</Hl> (Django, requests, lodash, axios and others).{" "}
          <Hl>60 contain a real, known bug</Hl>: a published security fix played backwards, so the pull request puts the bug back in. <Hl>27 are clean</Hl>: ordinary
          changes with no known bug. Because we know where every bug is, we can count exactly what each reviewer got right and wrong.
        </p>
      </div>
      <h3 className="lp-h3">The scores</h3>
      <TermList items={METRICS} />
      <h3 className="lp-h3">The setups we compared</h3>
      <TermList items={SETUPS} />
      <p className="lp-fine">
        Ido ranges cover the single agent (Sonnet and Haiku, two runs each) and the multi-agent default, measured 13 Nov 2026. PR-Agent 0.49 ran once on the same
        87 pull requests.
      </p>
    </section>
  );
}

export function SingleVsMulti() {
  return (
    <section id="single-vs-multi" className="lp-sec lp-grid" aria-labelledby="svm-title">
      <p className="lp-kick">Single or multi-agent?</p>
      <h2 id="svm-title" className="lp-disp lp-h2">
        The honest answer: on today&apos;s tests, they are equal.
      </h2>
      <div className="lp-svm">
        <div className="lp-panel lp-panel-pad">
          <p className="lp-kick">Synthetic set · 45 small hand-built cases</p>
          <p>
            Each case is tiny, with one or two planted bugs. <Hl>Multi-agent found every bug</Hl> (recall 100%), but it also posted <Hl>4 extra comments</Hl> that were
            not the planted bugs. So its precision is <b>90%</b> against <b>100%</b> for the single agent (F1 0.95 against 0.99). That is why single looks better
            there.
          </p>
        </div>
        <div className="lp-panel lp-panel-pad">
          <p className="lp-kick">Real set · 87 real pull requests</p>
          <p>
            Here <Hl>they are equal</Hl>: precision multi 86%, single 84–85% (two runs); F1 0.77 against 0.76–0.79. Differences this small are within run-to-run
            noise. Multi costs about 30% more ($0.013 against $0.010 per review) and takes twice as long (19 s against about 10 s).
          </p>
        </div>
        <div className="lp-panel lp-panel-pad lp-svm-live">
          <p className="lp-kick">What runs live</p>
          <p>
            <Hl>The live server runs the single pipeline plus the gate</Hl>: each finding must quote the diff, or it is not posted. <b>Multi-agent</b> adds an AI
            verifier and a judge, and is a setting. It is built for large, mixed pull requests, which these test sets do not contain yet.
          </p>
        </div>
      </div>
      <p className="lp-fine">
        Sources: Ido final report, sections 8.3 to 8.5, and the real-world report (measured 13 Nov 2026). One or two runs per setup.
      </p>
    </section>
  );
}
