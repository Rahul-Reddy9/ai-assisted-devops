import { RefreshCw } from "lucide-react";
import type { DeploymentsHealthResponse } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { formatTimestamp } from "../../utils/formatters";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";
import { DeploymentStatusBadge } from "./DeploymentStatusBadge";

export function RuntimeHealthPanel({
  health,
  loading,
  error,
  onForceRefresh,
}: {
  health: DeploymentsHealthResponse | null;
  loading: boolean;
  error: unknown;
  onForceRefresh: () => void;
}) {
  return (
    <Card className="p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Runtime & Component Health</h2>
          <p className="text-xs text-slate-400">
            Live application readiness and probed service dependencies (distinct from CI/CD
            pipeline history).
          </p>
        </div>
        <Button variant="secondary" isLoading={loading} onClick={onForceRefresh}>
          <RefreshCw
            className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
            aria-hidden="true"
          />
          <span>Probe Health</span>
        </Button>
      </div>

      {error ? (
        <ErrorAlert {...formatApiErrorMessage(error)} title="Failed to load runtime health" />
      ) : loading && !health ? (
        <div className="space-y-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : !health ? (
        <EmptyState
          title="Runtime health unavailable"
          description="Unable to read runtime component health."
        />
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs">
            <div className="flex items-center gap-2">
              <span className="text-slate-400">Overall Runtime Status:</span>
              <DeploymentStatusBadge status={health.overall_status} />
            </div>
            <span className="text-slate-400">
              Probed: {formatTimestamp(health.collected_at)} · Vector Store:{" "}
              <span className="font-mono text-slate-200">{health.runtime.vector_store}</span>
            </span>
          </div>

          {health.components.length === 0 ? (
            <EmptyState
              title="No component probes reported"
              description="The backend health snapshot returned zero component entries."
            />
          ) : (
            <ul className="grid gap-3 sm:grid-cols-2">
              {health.components.map((comp, idx) => {
                const name =
                  typeof comp.name === "string" ? comp.name : `component-${idx + 1}`;
                const status = typeof comp.status === "string" ? comp.status : "unknown";
                const detail =
                  typeof comp.detail === "string"
                    ? comp.detail
                    : typeof comp.message === "string"
                      ? comp.message
                      : null;
                return (
                  <li
                    key={name}
                    className="flex items-start justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs"
                  >
                    <div className="space-y-1">
                      <p className="font-medium text-slate-100">{name}</p>
                      {detail ? <p className="text-slate-400">{detail}</p> : null}
                    </div>
                    <DeploymentStatusBadge status={status} />
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}
