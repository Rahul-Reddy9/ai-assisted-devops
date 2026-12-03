import { RefreshCw } from "lucide-react";
import { ComponentHealthSection } from "../components/observability/ComponentHealthSection";
import { MetricsSummarySection } from "../components/observability/MetricsSummarySection";
import { TimeseriesChartCard } from "../components/observability/TimeseriesChartCard";
import { Button } from "../components/ui/Button";
import { PageHeader } from "../components/ui/PageHeader";
import { useObservabilityData } from "../hooks/useObservabilityData";
import { findNavRoute } from "../routes/navigation";
import { formatTimestampWithDate } from "../utils/formatters";

export function ObservabilityPage() {
  const meta = findNavRoute("/observability");
  const {
    health,
    summary,
    timeseries,
    summaryWindow,
    timeseriesMetric,
    timeseriesWindow,
    setSummaryWindow,
    setTimeseriesMetric,
    setTimeseriesWindow,
    autoRefresh,
    setAutoRefresh,
    isRefreshing,
    lastRefreshedAt,
    manualRefresh,
  } = useObservabilityData({ includeTimeseries: true });

  return (
    <div className="space-y-6">
      <PageHeader
        title={meta?.label ?? "Observability"}
        description={
          meta?.shortDescription ??
          "Component probe diagnostics, HTTP latency summaries, and Prometheus series."
        }
        actions={
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="text-xs text-slate-400">
              {lastRefreshedAt
                ? `Last updated ${formatTimestampWithDate(lastRefreshedAt)}`
                : "Awaiting telemetry…"}
            </span>
            <Button
              variant="ghost"
              aria-pressed={autoRefresh}
              onClick={() => setAutoRefresh((prev) => !prev)}
              className="border border-slate-800 text-xs"
            >
              {autoRefresh ? "Auto-refresh: 30s" : "Auto-refresh: Off"}
            </Button>
            <Button
              variant="secondary"
              isLoading={isRefreshing}
              onClick={() => void manualRefresh()}
              aria-label="Refresh observability telemetry"
              className="text-xs"
            >
              <RefreshCw
                className={isRefreshing ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
                aria-hidden="true"
              />
              <span>{isRefreshing ? "Refreshing..." : "Refresh"}</span>
            </Button>
          </div>
        }
      />

      <ComponentHealthSection
        data={health.data}
        loading={health.loading}
        error={health.error}
      />

      <MetricsSummarySection
        data={summary.data}
        window={summaryWindow}
        onWindowChange={setSummaryWindow}
        loading={summary.loading}
        error={summary.error}
      />

      <TimeseriesChartCard
        data={timeseries.data}
        selectedMetric={timeseriesMetric}
        selectedWindow={timeseriesWindow}
        onMetricChange={setTimeseriesMetric}
        onWindowChange={setTimeseriesWindow}
        loading={timeseries.loading}
        error={timeseries.error}
      />
    </div>
  );
}
