import { ArrowRight, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { ComponentHealthSection } from "../components/observability/ComponentHealthSection";
import { MetricsSummarySection } from "../components/observability/MetricsSummarySection";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { PageHeader } from "../components/ui/PageHeader";
import { useObservabilityData } from "../hooks/useObservabilityData";
import { findNavRoute } from "../routes/navigation";
import { formatTimestampWithDate } from "../utils/formatters";

export function OverviewPage() {
  const meta = findNavRoute("/overview");
  const {
    health,
    summary,
    summaryWindow,
    setSummaryWindow,
    isRefreshing,
    lastRefreshedAt,
    manualRefresh,
  } = useObservabilityData({ includeTimeseries: false });

  return (
    <div className="space-y-6">
      <PageHeader
        title={meta?.label ?? "Overview"}
        description={
          meta?.shortDescription ??
          "Infrastructure status, readiness posture, and active control plane summary."
        }
        actions={
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="text-xs text-slate-400">
              {lastRefreshedAt
                ? `Updated ${formatTimestampWithDate(lastRefreshedAt)}`
                : "Loading status…"}
            </span>
            <Button
              variant="secondary"
              isLoading={isRefreshing}
              onClick={() => void manualRefresh()}
              aria-label="Refresh overview telemetry"
              className="text-xs"
            >
              <RefreshCw
                className={isRefreshing ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
                aria-hidden="true"
              />
              <span>{isRefreshing ? "Refreshing..." : "Refresh"}</span>
            </Button>
            <Link
              to="/observability"
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md border border-indigo-500/50 bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white transition-colors hover:bg-indigo-500"
            >
              <span>Full Observability</span>
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>
        }
      />

      <ComponentHealthSection
        data={health.data}
        loading={health.loading}
        error={health.error}
        compact
      />

      <MetricsSummarySection
        data={summary.data}
        window={summaryWindow}
        onWindowChange={setSummaryWindow}
        loading={summary.loading}
        error={summary.error}
        compact
      />

      <Card className="flex flex-col gap-2 p-4 text-xs text-slate-400 sm:flex-row sm:items-center sm:justify-between">
        <p>
          Explore Prometheus range charts, scrape target diagnostics, and engine telemetry on the{" "}
          <Link to="/observability" className="font-medium text-indigo-300 hover:underline">
            Observability
          </Link>{" "}
          view.
        </p>
        <span className="font-mono text-slate-500">Background jobs UI slated for next stage</span>
      </Card>
    </div>
  );
}
