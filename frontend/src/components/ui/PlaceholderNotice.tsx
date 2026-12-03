import { Construction } from "lucide-react";
import { Badge } from "./Badge";
import { Card } from "./Card";

export function PlaceholderNotice({
  sectionTitle,
  stageTarget,
  summary,
  plannedEndpoints,
}: {
  sectionTitle: string;
  stageTarget: string;
  summary: string;
  plannedEndpoints: string[];
}) {
  return (
    <Card className="space-y-4 p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-md border border-indigo-500/30 bg-indigo-500/10 text-indigo-300">
            <Construction className="h-4 w-4" aria-hidden="true" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-slate-100">{sectionTitle}</h2>
            <p className="text-xs text-slate-400">Foundation view — Stage 9.4.2.1</p>
          </div>
        </div>
        <Badge variant="accent">Not implemented · Target {stageTarget}</Badge>
      </div>

      <p className="text-sm leading-relaxed text-slate-300">{summary}</p>

      <div className="rounded-md border border-slate-800 bg-slate-950/70 p-3.5">
        <p className="mb-2 text-xs font-medium uppercase tracking-wider text-slate-400">
          API integration target
        </p>
        <ul className="space-y-1 font-mono text-xs text-slate-300">
          {plannedEndpoints.map((endpoint) => (
            <li key={endpoint}>{endpoint}</li>
          ))}
        </ul>
      </div>
    </Card>
  );
}
