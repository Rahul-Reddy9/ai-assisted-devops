import { ExternalLink, RefreshCw, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { DEPLOYMENTS_MAX_WORKFLOW_LIMIT } from "../../services/deploymentsApi";
import type { DeploymentsWorkflowsResponse } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { formatTimestamp } from "../../utils/formatters";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";
import { DeploymentStatusBadge, isValidHttpsUrl } from "./DeploymentStatusBadge";

function formatDuration(startIso: string | null, endIso: string | null): string | null {
  if (!startIso || !endIso) {
    return null;
  }
  const startMs = Date.parse(startIso);
  const endMs = Date.parse(endIso);
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs < startMs) {
    return null;
  }
  const sec = Math.round((endMs - startMs) / 1000);
  if (sec < 60) {
    return `${sec}s`;
  }
  const mins = Math.floor(sec / 60);
  const rem = sec % 60;
  return `${mins}m ${rem}s`;
}

export function WorkflowRunsPanel({
  data,
  loading,
  error,
  branch,
  status,
  limit,
  onApplyFilters,
  onClearFilters,
  onLoadMore,
  onRetry,
}: {
  data: DeploymentsWorkflowsResponse | null;
  loading: boolean;
  error: unknown;
  branch: string;
  status: string;
  limit: number;
  onApplyFilters: (nextBranch: string, nextStatus: string) => void;
  onClearFilters: () => void;
  onLoadMore: () => void;
  onRetry: () => void;
}) {
  const [branchDraft, setBranchDraft] = useState(branch);
  const [statusDraft, setStatusDraft] = useState(status);

  const handleFilterSubmit = (event: FormEvent) => {
    event.preventDefault();
    onApplyFilters(branchDraft.trim(), statusDraft.trim());
  };

  const handleReset = () => {
    setBranchDraft("");
    setStatusDraft("");
    onClearFilters();
  };

  return (
    <Card className="p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-100">CI/CD Workflow Runs</h2>
          <p className="text-xs text-slate-400">
            Read-only GitHub Actions workflow execution history (bounded up to{" "}
            {DEPLOYMENTS_MAX_WORKFLOW_LIMIT} runs).
          </p>
        </div>
        {data?.repository ? (
          <span className="font-mono text-xs text-slate-400">{data.repository}</span>
        ) : null}
      </div>

      <form onSubmit={handleFilterSubmit} className="flex flex-wrap items-end gap-3">
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Branch</span>
          <input
            type="text"
            value={branchDraft}
            onChange={(e) => setBranchDraft(e.target.value)}
            placeholder="main"
            className="w-40 rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Status</span>
          <select
            value={statusDraft}
            onChange={(e) => setStatusDraft(e.target.value)}
            className="rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">All statuses</option>
            <option value="completed">completed</option>
            <option value="in_progress">in_progress</option>
            <option value="queued">queued</option>
          </select>
        </label>
        <Button type="submit" variant="primary" disabled={loading}>
          Apply Filters
        </Button>
        {(branch || status || branchDraft || statusDraft) && (
          <Button variant="ghost" disabled={loading} onClick={handleReset}>
            <X className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Clear Filters</span>
          </Button>
        )}
      </form>

      {error ? (
        <div className="space-y-2">
          <ErrorAlert {...formatApiErrorMessage(error)} title="Failed to load workflow runs" />
          <Button variant="secondary" onClick={onRetry}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            <span>Retry</span>
          </Button>
        </div>
      ) : loading && !data ? (
        <div className="space-y-2">
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      ) : data?.source === "unavailable" ? (
        <div
          role="status"
          className="rounded-md border border-amber-500/40 bg-amber-950/30 p-3.5 text-xs text-amber-100"
        >
          <p className="font-semibold">Workflow data unavailable</p>
          <p className="mt-1 text-amber-200/90">
            {data.unavailable_reason || "GitHub Actions workflow data could not be retrieved."}
          </p>
        </div>
      ) : !data || data.items.length === 0 ? (
        <EmptyState
          title="No workflow runs found"
          description="No workflow runs matched the active repository and filter criteria."
        />
      ) : (
        <div className="space-y-3">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-slate-800 text-xs text-slate-400">
                  <th className="py-2 pr-3 font-medium">Workflow</th>
                  <th className="py-2 pr-3 font-medium">Branch / Event</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 pr-3 font-medium">Duration</th>
                  <th className="py-2 pr-3 font-medium">Updated</th>
                  <th className="py-2 text-right font-medium">Link</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {data.items.map((run) => {
                  const dur = formatDuration(run.created_at, run.updated_at);
                  const validUrl = isValidHttpsUrl(run.html_url);
                  return (
                    <tr key={run.run_id} className="hover:bg-slate-800/40">
                      <td className="py-2.5 pr-3">
                        <div className="font-medium text-slate-100">{run.name}</div>
                        <div className="font-mono text-xs text-slate-400">
                          #{run.run_id}
                          {run.head_sha ? ` · ${run.head_sha.slice(0, 7)}` : ""}
                        </div>
                      </td>
                      <td className="py-2.5 pr-3 text-xs text-slate-300">
                        <span className="font-mono">{run.branch || "—"}</span>
                        {run.event ? ` (${run.event})` : ""}
                      </td>
                      <td className="py-2.5 pr-3">
                        <DeploymentStatusBadge status={run.status} conclusion={run.conclusion} />
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-xs text-slate-300">
                        {dur || "—"}
                      </td>
                      <td className="py-2.5 pr-3 text-xs text-slate-300">
                        {run.updated_at ? formatTimestamp(run.updated_at) : "—"}
                      </td>
                      <td className="py-2.5 text-right">
                        {validUrl ? (
                          <a
                            href={run.html_url!}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-xs font-medium text-indigo-400 hover:text-indigo-300"
                          >
                            <span>View</span>
                            <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          </a>
                        ) : (
                          <span className="text-xs text-slate-500">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {data.items.length >= limit && limit < DEPLOYMENTS_MAX_WORKFLOW_LIMIT ? (
            <Button variant="secondary" disabled={loading} onClick={onLoadMore}>
              Load More Workflows
            </Button>
          ) : null}
        </div>
      )}
    </Card>
  );
}
