import { PageHeader } from "../components/ui/PageHeader";
import { PlaceholderNotice } from "../components/ui/PlaceholderNotice";
import { findNavRoute } from "../routes/navigation";

export function SectionPlaceholderPage({
  routePath,
  summary,
}: {
  routePath: string;
  summary: string;
}) {
  const meta = findNavRoute(routePath);
  const title = meta?.label ?? "Dashboard Section";
  const description = meta?.shortDescription ?? "Stage 9.4.2.1 foundation placeholder view.";
  const stageTarget = meta?.stageLabel ?? "Subsequent Stage";
  const plannedEndpoints = meta?.plannedEndpoints ?? [];

  return (
    <div className="space-y-6">
      <PageHeader title={title} description={description} />
      <PlaceholderNotice
        sectionTitle={`${title} Workspace`}
        stageTarget={stageTarget}
        summary={summary}
        plannedEndpoints={plannedEndpoints}
      />
    </div>
  );
}
