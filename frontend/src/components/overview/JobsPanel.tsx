import {
  CheckCircle2,
  Clock,
  Eye,
  Layers,
  Loader2,
  X,
  XCircle,
} from "lucide-react";
import type { FormattedSliceError, SliceState } from "../../hooks/asyncSlice";
import type { JobFilterStatus } from "../../hooks/useJobsData";
import { JOB_STATUSES } from "../../services/jobsApi";
import type { JobListResponse, JobResponse, JobStatus, UserProfile } from "../../types/api";
import { formatTimestampWithDate } from "../../utils/formatters";
import { hasPermission, hasRole } from "../../utils/permissions";
import { Badge, type BadgeVariant } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

interface JobsPanelProps {
  jobs: SliceState<JobListResponse>;
  statusFilter: JobFilterStatus;
  onStatusFilterChange: (status: JobFilterStatus) => void;
  limit: number;
  offset: number;
  onOffsetChange: (offset: number) => void;
  selectedJobId: string | null;
  detail: SliceState<JobResponse>;
  onSelectJob: (jobId: string) => void;
  onClearSelectedJob: () => void;
  cancellingJobId: string | null;
  cancelNotice: string | null;
  cancelError: FormattedSliceError | null;
  onCancelJob: (jobId: string) => void;
  user: UserProfile | null;
}

const JOB_STATUS_CONFIG: Record<
  JobStatus,
  { label: string; variant: BadgeVariant; Icon: typeof Clock }
> = {
  queued: { label: "Queued", variant: "neutral", Icon: Clock },
  running: { label: "Running", variant: "accent", Icon: Loader2 },
  succeeded: { label: "Succeeded", variant: "success", Icon: CheckCircle2 },
  failed: { label: "Failed", variant: "danger", Icon: XCircle },
  cancelled: { label: "Cancelled", variant: "warning", Icon: XCircle },
};

function JobStatusBadge({ status }: { status: JobStatus }) {
  const config = JOB_STATUS_CONFIG[status];
  const { Icon } = config;
  return (
    <Badge variant={config.variant}>
      <Icon
        className={
          status === "running"
            ? "mr-1 h-3.5 w-3.5 shrink-0 animate-spin"
            : "mr-1 h-3.5 w-3.5 shrink-0"
        }
        aria-hidden="true"
      />
      <span>{config.label}</span>
    </Badge>
  );
}

function formatSafeJson(value: unknown): string {
  if (value === null || value === undefined) {
    return "null";
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function JobsPanel({
  jobs,
  statusFilter,
  onStatusFilterChange,
  limit,
  offset,
  onOffsetChange,
  selectedJobId,
  detail,
  onSelectJob,
  onClearSelectedJob,
  cancellingJobId,
  cancelNotice,
  cancelError,
  onCancelJob,
  user,
}: JobsPanelProps) {
  const canCancelJobs =
    hasPermission(user, "jobs:cancel") && hasRole(user, "operator", "admin");
  const isViewerOnly = user?.role === "viewer";

  const total = jobs.data?.total ?? 0;
  const itemCount = jobs.data?.items.length ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + itemCount < total;

  return (
    <Card className="space-y-5 p-5 sm:p-6">
      <div className="flex flex-col gap-3 border-b border-slate-800 pb-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-base font-semibold text-slate-100">Background Jobs</h2>
            {jobs.data && <Badge variant="neutral">{jobs.data.total} total</Badge>}
          </div>
          <p className="text-xs text-slate-400">
            {isViewerOnly
              ? "Viewer scope: displaying background jobs created by your account."
              : "Operator/Admin scope: displaying workspace background jobs with cooperative cancellation."}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <label htmlFor="jobs-status-filter" className="text-xs font-medium text-slate-300">
            Status
          </label>
          <select
            id="jobs-status-filter"
            value={statusFilter}
            onChange={(event) => onStatusFilterChange(event.target.value as JobFilterStatus)}
            className="min-h-9 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-100 focus:border-indigo-500"
          >
            <option value="">All statuses</option>
            {JOB_STATUSES.map((status) => (
              <option key={status} value={status}>
                {JOB_STATUS_CONFIG[status].label}
              </option>
            ))}
          </select>
        </div>
      </div>

      {cancelNotice && (
        <div
          role="status"
          className="rounded-md border border-emerald-500/40 bg-emerald-950/30 p-3 text-xs text-emerald-100"
        >
          {cancelNotice}
        </div>
      )}

      {cancelError && (
        <ErrorAlert
          title={cancelError.title}
          message={cancelError.message}
          code={cancelError.code}
          requestId={cancelError.requestId}
        />
      )}

      {jobs.error && (
        <ErrorAlert
          title={jobs.error.title}
          message={jobs.error.message}
          code={jobs.error.code}
          requestId={jobs.error.requestId}
        />
      )}

      {jobs.loading && !jobs.data ? (
        <div className="space-y-2.5">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : !jobs.data ? null : jobs.data.items.length === 0 ? (
        <EmptyState
          icon={<Layers className="h-5 w-5" aria-hidden="true" />}
          title="No background jobs found"
          description={
            statusFilter
              ? `No ${statusFilter} background jobs matched the selected filter.`
              : isViewerOnly
                ? "No background jobs have been created under your account yet."
                : "No background jobs have been queued or executed yet."
          }
        />
      ) : (
        <div className="space-y-3">
          <div
            tabIndex={0}
            role="region"
            aria-labelledby="overview-jobs-table-caption"
            className="overflow-x-auto rounded-md border border-slate-800"
          >
            <table className="w-full min-w-[680px] border-collapse text-left text-xs sm:text-sm">
              <caption id="overview-jobs-table-caption" className="sr-only">
                Background control-plane jobs, progress, timestamps, and authorized actions
              </caption>
              <thead className="bg-slate-950/80 text-xs font-medium uppercase tracking-wider text-slate-400">
                <tr>
                  <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                    Job
                  </th>
                  <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                    Status
                  </th>
                  <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                    Progress
                  </th>
                  <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                    Created
                  </th>
                  <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5 text-right">
                    Actions
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {jobs.data.items.map((job) => {
                  const isCancellable =
                    job.status === "queued" || (job.status === "running" && !job.cancel_requested);
                  const isCancelling = cancellingJobId === job.id;
                  const isSelected = selectedJobId === job.id;

                  const boundedProgress = Math.min(100, Math.max(0, job.progress));

                  return (
                    <tr key={job.id} className="hover:bg-slate-800/30">
                      <th scope="row" className="px-3.5 py-3 font-medium text-slate-100">
                        <div>{job.job_type}</div>
                        <div className="font-mono text-[11px] font-normal text-slate-500">
                          {job.id}
                        </div>
                      </th>
                      <td className="px-3.5 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <JobStatusBadge status={job.status} />
                          {job.status === "running" && job.cancel_requested && (
                            <Badge variant="warning">Cancel requested</Badge>
                          )}
                        </div>
                      </td>
                      <td className="px-3.5 py-3">
                        <div className="flex items-center gap-2">
                          <progress
                            value={boundedProgress}
                            max={100}
                            aria-label={`Progress for ${job.job_type}`}
                            className="h-1.5 w-20 overflow-hidden rounded-full accent-indigo-500"
                          />
                          <span className="font-mono text-xs text-slate-300">
                            {boundedProgress}%
                          </span>
                        </div>
                      </td>
                      <td className="px-3.5 py-3 text-xs text-slate-300">
                        <div className="font-mono">{formatTimestampWithDate(job.created_at)}</div>
                        {job.finished_at && (
                          <div className="font-mono text-[11px] text-slate-500">
                            Finished {formatTimestampWithDate(job.finished_at)}
                          </div>
                        )}
                      </td>
                      <td className="px-3.5 py-3 text-right">
                        <div className="inline-flex items-center justify-end gap-2">
                          <Button
                            variant="ghost"
                            aria-expanded={isSelected}
                            onClick={() =>
                              isSelected ? onClearSelectedJob() : onSelectJob(job.id)
                            }
                            aria-label={`Inspect job ${job.job_type} (${job.id})`}
                            className="min-h-8 border border-slate-800 px-2.5 py-1 text-xs"
                          >
                            <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>{isSelected ? "Hide" : "Inspect"}</span>
                          </Button>

                          {canCancelJobs && (
                            <Button
                              variant="danger"
                              disabled={!isCancellable}
                              isLoading={isCancelling}
                              onClick={() => onCancelJob(job.id)}
                              aria-label={`Cancel job ${job.job_type} (${job.id})`}
                              className="min-h-8 px-2.5 py-1 text-xs"
                            >
                              <span>
                                {isCancelling
                                  ? "Cancelling..."
                                  : job.status === "running" && job.cancel_requested
                                    ? "Cancelling"
                                    : "Cancel"}
                              </span>
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {(hasPrev || hasNext) && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
              <span>
                Showing {offset + 1}–{offset + itemCount} of {total}
              </span>
              <div className="flex items-center gap-2">
                <Button
                  variant="secondary"
                  disabled={!hasPrev}
                  onClick={() => onOffsetChange(Math.max(0, offset - limit))}
                  className="min-h-8 px-2.5 py-1 text-xs"
                >
                  Previous
                </Button>
                <Button
                  variant="secondary"
                  disabled={!hasNext}
                  onClick={() => onOffsetChange(offset + limit)}
                  className="min-h-8 px-2.5 py-1 text-xs"
                >
                  Next
                </Button>
              </div>
            </div>
          )}
        </div>
      )}

      {selectedJobId && (
        <section
          aria-label="Selected job details"
          className="space-y-4 rounded-md border border-slate-700 bg-slate-950/80 p-4"
        >
          <div className="flex items-center justify-between gap-2 border-b border-slate-800 pb-3">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">Job Details</h3>
              <p className="font-mono text-xs text-slate-400">{selectedJobId}</p>
            </div>
            <Button
              variant="ghost"
              onClick={onClearSelectedJob}
              aria-label="Close job details"
              className="min-h-8 border border-slate-800 px-2.5 py-1 text-xs"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Close</span>
            </Button>
          </div>

          {detail.loading && !detail.data && <Skeleton className="h-28 w-full" />}

          {detail.error && (
            <ErrorAlert
              title={detail.error.title}
              message={detail.error.message}
              code={detail.error.code}
              requestId={detail.error.requestId}
            />
          )}

          {detail.data && (
            <div className="space-y-4 text-xs">
              <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <div>
                  <dt className="text-slate-500">Type</dt>
                  <dd className="mt-0.5 font-medium text-slate-200">{detail.data.job_type}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Status</dt>
                  <dd className="mt-0.5">
                    <JobStatusBadge status={detail.data.status} />
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Created By (User ID)</dt>
                  <dd className="mt-0.5 font-mono text-slate-300">{detail.data.created_by}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Timeout</dt>
                  <dd className="mt-0.5 font-mono text-slate-300">
                    {detail.data.timeout_seconds}s
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Started</dt>
                  <dd className="mt-0.5 font-mono text-slate-300">
                    {formatTimestampWithDate(detail.data.started_at)}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Finished</dt>
                  <dd className="mt-0.5 font-mono text-slate-300">
                    {formatTimestampWithDate(detail.data.finished_at)}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Queue Deadline</dt>
                  <dd className="mt-0.5 font-mono text-slate-300">
                    {formatTimestampWithDate(detail.data.queue_deadline_at)}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Execution Deadline</dt>
                  <dd className="mt-0.5 font-mono text-slate-300">
                    {formatTimestampWithDate(detail.data.deadline_at)}
                  </dd>
                </div>
              </dl>

              {detail.data.error_message && (
                <ErrorAlert title="Job execution error" message={detail.data.error_message} />
              )}

              <div className="grid gap-3 md:grid-cols-2">
                <div className="space-y-1">
                  <p className="font-medium text-slate-300">Payload</p>
                  <pre className="max-h-44 overflow-auto rounded border border-slate-800 bg-slate-900/90 p-2.5 font-mono text-[11px] text-slate-200">
                    {formatSafeJson(detail.data.payload)}
                  </pre>
                </div>
                <div className="space-y-1">
                  <p className="font-medium text-slate-300">Result</p>
                  <pre className="max-h-44 overflow-auto rounded border border-slate-800 bg-slate-900/90 p-2.5 font-mono text-[11px] text-slate-200">
                    {formatSafeJson(detail.data.result)}
                  </pre>
                </div>
              </div>
            </div>
          )}
        </section>
      )}
    </Card>
  );
}
