import { RefreshCw } from "lucide-react";
import type {
  FinOpsAnomaliesResponse,
  FinOpsForecastResponse,
  FinOpsRecommendationsResponse,
  FinOpsSummaryResponse,
} from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { formatTimestamp } from "../../utils/formatters";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

function formatMoney(amount: number, currency: string): string {
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: currency || "USD",
      maximumFractionDigits: 2,
    }).format(amount);
  } catch {
    return `${currency || "USD"} ${amount.toFixed(2)}`;
  }
}

export function FinOpsOverview({
  summary,
  anomalies,
  forecast,
  recommendations,
  loading,
  error,
  onRetry,
  onNavigateTab,
}: {
  summary: FinOpsSummaryResponse | null;
  anomalies: FinOpsAnomaliesResponse | null;
  forecast: FinOpsForecastResponse | null;
  recommendations: FinOpsRecommendationsResponse | null;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  onNavigateTab: (tab: "import" | "analysis" | "anomalies" | "forecast" | "recommendations") => void;
}) {
  if (error) {
    return (
      <div className="space-y-3">
        <ErrorAlert {...formatApiErrorMessage(error)} title="Failed to load FinOps overview" />
        <Button variant="secondary" onClick={onRetry}>
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          <span>Retry</span>
        </Button>
      </div>
    );
  }

  if (loading || !summary) {
    return (
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }

  const isEmpty = summary.source === "empty" || summary.summary.total_records === 0;
  const currency = summary.summary.currency || "USD";

  if (isEmpty) {
    return (
      <Card className="p-6">
        <EmptyState
          title="No billing dataset loaded"
          description="Import a CSV or JSON billing file, or load the labeled synthetic demo dataset to explore cost analysis, anomaly detection, and forecasting."
          action={
            <Button variant="primary" onClick={() => onNavigateTab("import")}>
              Go to Billing Import
            </Button>
          }
        />
      </Card>
    );
  }

  const topServices = Object.entries(summary.summary.service_costs)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5);
  const topAccounts = Object.entries(summary.summary.account_costs)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5);

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card className="p-4">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs text-slate-400">Net Cloud Spend</p>
            <Badge variant={summary.source === "synthetic_demo" ? "warning" : "success"}>
              {summary.source === "synthetic_demo" ? "Synthetic Demo" : "Imported"}
            </Badge>
          </div>
          <p className="mt-1 text-2xl font-semibold text-slate-100">
            {formatMoney(summary.summary.total_cost, currency)}
          </p>
          <p className="mt-1 text-xs text-slate-400">
            {summary.summary.total_records} records · Gross{" "}
            {formatMoney(summary.summary.gross_cost, currency)}
          </p>
        </Card>

        <Card className="p-4">
          <p className="text-xs text-slate-400">Detected Anomalies</p>
          <p className="mt-1 text-2xl font-semibold text-slate-100">
            {anomalies ? anomalies.summary.total_anomalies : "—"}
          </p>
          <p className="mt-1 text-xs text-slate-400">
            {anomalies?.insufficient_data
              ? "Insufficient history for baseline"
              : anomalies
                ? `Excess ${formatMoney(anomalies.summary.total_excess_spend, anomalies.summary.currency)}`
                : "Unavailable"}
          </p>
        </Card>

        <Card className="p-4">
          <p className="text-xs text-slate-400">
            Projected Spend ({forecast ? `${forecast.horizon_days}d` : "—"})
          </p>
          <p className="mt-1 text-2xl font-semibold text-slate-100">
            {forecast && !forecast.insufficient_data
              ? formatMoney(forecast.summary.total_projected_cost, forecast.summary.currency)
              : "—"}
          </p>
          <p className="mt-1 text-xs text-slate-400">
            {forecast?.insufficient_data
              ? "Insufficient history for forecast"
              : forecast
                ? `Trend: ${forecast.summary.trend}`
                : "Unavailable"}
          </p>
        </Card>

        <Card className="p-4">
          <p className="text-xs text-slate-400">Optimization Recommendations</p>
          <p className="mt-1 text-2xl font-semibold text-slate-100">
            {recommendations && recommendations.inventory_available
              ? recommendations.summary.recommendations_count
              : "—"}
          </p>
          <p className="mt-1 text-xs text-slate-400">
            {recommendations && recommendations.inventory_available
              ? `Est. ${formatMoney(recommendations.summary.total_monthly_savings, recommendations.summary.currency)}/mo`
              : "No resource inventory loaded"}
          </p>
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-base font-semibold text-slate-100">Top Services</h2>
            {summary.summary.period_start && summary.summary.period_end ? (
              <span className="text-xs text-slate-400">
                {formatTimestamp(summary.summary.period_start)} –{" "}
                {formatTimestamp(summary.summary.period_end)}
              </span>
            ) : null}
          </div>
          {topServices.length === 0 ? (
            <p className="text-xs text-slate-400">No service breakdown available.</p>
          ) : (
            <ul className="space-y-2 text-sm">
              {topServices.map(([svc, cost]) => (
                <li
                  key={svc}
                  className="flex items-center justify-between rounded-md border border-slate-800 bg-slate-950/60 px-3 py-2"
                >
                  <span className="font-medium text-slate-200">{svc}</span>
                  <span className="font-mono text-slate-100">{formatMoney(cost, currency)}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card className="p-5">
          <h2 className="mb-3 text-base font-semibold text-slate-100">Top Accounts</h2>
          {topAccounts.length === 0 ? (
            <p className="text-xs text-slate-400">No account breakdown available.</p>
          ) : (
            <ul className="space-y-2 text-sm">
              {topAccounts.map(([acct, cost]) => (
                <li
                  key={acct}
                  className="flex items-center justify-between rounded-md border border-slate-800 bg-slate-950/60 px-3 py-2"
                >
                  <span className="font-mono text-xs text-slate-200">{acct}</span>
                  <span className="font-mono text-slate-100">{formatMoney(cost, currency)}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
