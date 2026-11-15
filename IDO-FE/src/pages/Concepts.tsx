import { BookOpen, Compass } from "lucide-react";
import { api } from "../api";
import { Empty, ErrorState, Loading, PageHeader } from "../components/ui";
import { href, useAsync } from "../lib";
import type { Concept } from "../types";

const CATEGORY_LABEL: Record<string, string> = {
  security: "Security",
  correctness: "Correctness",
  concurrency: "Concurrency",
  performance: "Performance",
  contract: "Contracts",
  tests: "Tests",
  style: "Readability",
};
const ORDER = Object.keys(CATEGORY_LABEL);

function ConceptDetail({ c }: { c: Concept }) {
  return (
    <article className="rise max-w-3xl">
      <p className="text-sm">
        <a className="link" href={href("/concepts")}>
          All concepts
        </a>
      </p>
      <p className="eyebrow mb-2 mt-6">{CATEGORY_LABEL[c.category] ?? c.category}</p>
      <h1 className="text-3xl font-medium tracking-tight text-fg sm:text-4xl">{c.title}</h1>
      <p className="mt-3 text-[17px] leading-relaxed text-fg">{c.summary}</p>
      <p className="mt-4 leading-relaxed text-fg/85">{c.explanation}</p>

      <section aria-labelledby="example" className="mt-8">
        <h2 id="example" className="eyebrow mb-3">
          A tiny example ({c.example.language})
        </h2>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="card p-4">
            <p className="text-xs font-medium uppercase tracking-wide text-danger">Risky</p>
            <pre className="code mt-2 whitespace-pre-wrap break-words">{c.example.risky}</pre>
          </div>
          <div className="card p-4">
            <p className="text-xs font-medium uppercase tracking-wide text-ok">Safer</p>
            <pre className="code mt-2 whitespace-pre-wrap break-words">{c.example.safer}</pre>
          </div>
        </div>
        <p className="mt-2 text-xs text-fg/80">
          The example shows the idea, not the fix for your pull request: your code is different, so work out the
          change yourself.
        </p>
      </section>

      <section aria-labelledby="ask" className="card mt-8 p-4">
        <h2 id="ask" className="font-medium text-fg">
          Ask yourself
        </h2>
        <p className="mt-1 text-fg/85">{c.question}</p>
      </section>

      {c.cwe.length > 0 && (
        <p className="mt-6 text-xs text-fg/80">
          Related weakness ids: <span className="font-mono">{c.cwe.join(", ")}</span> (the MITRE CWE list).
        </p>
      )}
    </article>
  );
}

/** The concept glossary that teaching-mode comments link to. Public: a student follows the link
 * from a pull request without an Ido account. */
export function Concepts({ id }: { id?: string }) {
  const res = useAsync(() => api.concepts(), []);
  if (res.error) return <ErrorState error={res.error} onRetry={res.reload} />;
  if (!res.data) return <Loading label="Loading concepts" />;
  const concepts = res.data.data;

  if (id) {
    const c = concepts.find((x) => x.id === id);
    if (!c)
      return (
        <Empty title="Concept not found" icon={Compass}>
          This concept is not in the glossary.{" "}
          <a className="link" href={href("/concepts")}>
            See all concepts
          </a>
        </Empty>
      );
    return <ConceptDetail c={c} />;
  }

  const groups = ORDER.map((cat) => ({ cat, items: concepts.filter((c) => c.category === cat) })).filter(
    (g) => g.items.length > 0,
  );
  return (
    <>
      <PageHeader
        eyebrow="Teaching mode"
        title="Concepts"
        description="Short explanations of the mistakes Ido points out in student pull requests, each with a tiny example and a question to think about."
      />
      {concepts.length === 0 ? (
        <Empty title="No concepts yet" icon={BookOpen} />
      ) : (
        groups.map((g) => (
          <section key={g.cat} aria-labelledby={`cat-${g.cat}`} className="mt-8 first:mt-0">
            <h2 id={`cat-${g.cat}`} className="eyebrow mb-3">
              {CATEGORY_LABEL[g.cat]}
            </h2>
            <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {g.items.map((c) => (
                <li key={c.id}>
                  <a className="card block h-full p-4 hover:bg-fg/[0.04]" href={href(`/concepts/${c.id}`)}>
                    <span className="block font-medium text-fg">{c.title}</span>
                    <span className="mt-1 block text-sm text-fg/80">{c.summary}</span>
                  </a>
                </li>
              ))}
            </ul>
          </section>
        ))
      )}
    </>
  );
}
