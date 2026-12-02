import { PageHeader } from "../components/ui";

// Placeholder: filled in by the dashboard rework.
export function RepositoryDetail({ id }: { id: number }) {
  return <PageHeader title="Repository" description={`Repository ${id}`} />;
}
