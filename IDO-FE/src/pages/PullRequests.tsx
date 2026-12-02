import { PullRequestList } from "../components/PullRequestList";
import { PageHeader } from "../components/ui";

export function PullRequests() {
  return (
    <>
      <PageHeader
        eyebrow="Reviews"
        title="Pull requests"
        description="Every pull request Ido has seen, newest first, under a heading for each repository (pick one above to see only its pull requests). Each row says how Ido reviewed it and what it found. Open one to read the findings."
      />
      <PullRequestList basePath="/pulls" />
    </>
  );
}
