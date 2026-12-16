import { AlertTriangle, Loader2, TrendingUp } from "lucide-react";
import { type FormEvent, useState } from "react";
import { FINOPS_MAX_FORECAST_DAYS, getFinOpsForecast } from "../../services/finopsApi";
import type { FinOpsForecastResponse, ForecastMethod } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";

export function ForecastPanel({
  activeDatasetId,
  useSynthetic,
  initialForecast,
}: {
  activeDatasetId: string | null;
  useSynthetic: boolean;
  initialForecast: FinOpsForecastResponse | null;
}) {
  const [horizonDays, setHorizonDays] = useState("30");
  const [method, setMethod] = useState<ForecastMethod>("linear_regression");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<FinOpsForecastResponse | null>(initialForecast);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (loading) {
      return;
    }
    setError(null);

    const parsedHorizon = Number.parseInt(horizonDays, 10);
    if (
      !Number.isInteger(parsedHorizon) ||
      parsedHorizon < 1 ||
      parsedHorizon > FINOPS_MAX_FORECAST_DAYS
    ) {
      setError(
        new Error(
          `Forecast horizon must be an integer between 1 and ${FINOPS_MAX_FORECAST_DAYS} days.`,
        ),
      );
      return;
    }

    setLoading(true);
    try {
      const res = await getFinOpsForecast({
        dataset_id: useSynthetic ? undefined : activeDatasetId || undefined,
        use_synthetic: useSynthetic,
        horizon_days: parsedHorizon,
        method,
      });
      setResult(res);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  const display = result ?? initialForecast;
  const points = display?.forecast.points ?? [];
  const maxVal = points.reduce((m, p) => Math.max(m, p.upper_bound, p.projected_cost), 1);

  return (
    <Card className="p-5 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Spend Forecast</h2>
          <p className="text-xs text-slate-400">
            Statistical expenditure projection (1–{FINOPS_MAX_FORECAST_DAYS} days) with P10/P50/P90
            uncertainty bounds.
          </p>
        </div>
        {display ? (
          <Badge variant={display.source === "synthetic_demo" ? "warning" : "neutral"}>
            Source: {display.source}
          </Badge>
        ) : null}
      </div>

      <form onSubmit={(e) => void handleSubmit(e)} className="flex flex-wrap items-end gap-3">
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Horizon (Days, 1–90)</span>
          <input
            type="number"
            min={1}
            max={FINOPS_MAX_FORECAST_DAYS}
            value={horizonDays}
            onChange={(e) => setHorizonDays(e.target.value)}
            className="w-36 rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
          />
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Method</span>
          <select
            value={method}
            onChange={(e) => setMethod(e.target.value as ForecastMethod)}
            className="rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
          >
            <option value="linear_regression">Linear Regression</option>
            <option value="weighted_moving_average">Weighted Moving Average</option>
            <option value="exponential_smoothing">Exponential Smoothing</option>
            <option value="historical_average">Historical Average</option>
          </select>
        </label>
        <Button type="submit" variant="primary" isLoading={loading}>
          {loading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              <span>Forecasting...</span>
            </>
          ) : (
            <>
              <TrendingUp className="h-4 w-4" aria-hidden="true" />
              <span>Run Forecast</span>
            </>
          )}
        </Button>
      </form>

      {error ? <ErrorAlert {...formatApiErrorMessage(error)} title="Forecast failed" /> : null}

      {display?.insufficient_data ? (
        <div
          role="status"
          className="flex items-start gap-3 rounded-md border border-amber-500/40 bg-amber-950/30 p-3.5 text-xs text-amber-100"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <p>
            {display.forecast.message ||
              "Insufficient historical billing days to generate a forecast."}
          </p>
        </div>
      ) : null}

      {points.length === 0 ? (
        <EmptyState
          title="No forecast points available"
          description="Import sufficient multi-day billing history or load the synthetic demo dataset to project future spend."
        />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">Projected Total (P50)</p>
              <p className="mt-1 font-mono text-lg font-semibold text-slate-100">
                {display?.summary.currency} {display?.summary.total_projected_cost.toFixed(2)}
              </p>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">Daily Average</p>
              <p className="mt-1 font-mono text-lg font-semibold text-slate-100">
                {display?.summary.currency} {display?.summary.daily_average_cost.toFixed(2)}
              </p>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">P10 – P90 Range</p>
              <p className="mt-1 font-mono text-sm font-semibold text-slate-200">
                {display?.summary.total_p10_cost.toFixed(2)} –{" "}
                {display?.summary.total_p90_cost.toFixed(2)} {display?.summary.currency}
              </p>
            </div>
          </div>

          <svg
            viewBox="0 0 600 140"
            role="img"
            aria-label="Projected daily spend trend"
            className="h-36 w-full rounded-md border border-slate-800 bg-slate-950/60 p-2"
          >
            <polyline
              fill="none"
              stroke="#818cf8"
              strokeWidth="2.5"
              points={points
                .map((pt, idx) => {
                  const x =
                    points.length === 1 ? 300 : 16 + (idx / (points.length - 1)) * 568;
                  const y = 124 - (pt.projected_cost / maxVal) * 108;
                  return `${x.toFixed(1)},${y.toFixed(1)}`;
                })
                .join(" ")}
            />
          </svg>

          <div className="max-h-60 overflow-y-auto overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="py-2 pr-3 font-medium">Date</th>
                  <th className="py-2 pr-3 text-right font-medium">P10</th>
                  <th className="py-2 pr-3 text-right font-medium">Projected (P50)</th>
                  <th className="py-2 text-right font-medium">P90</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {points.map((pt) => (
                  <tr key={pt.date}>
                    <td className="py-1.5 pr-3 font-mono text-slate-300">{pt.date}</td>
                    <td className="py-1.5 pr-3 text-right font-mono text-slate-400">
                      {pt.lower_bound.toFixed(2)}
                    </td>
                    <td className="py-1.5 pr-3 text-right font-mono text-slate-100">
                      {pt.projected_cost.toFixed(2)}
                    </td>
                    <td className="py-1.5 text-right font-mono text-slate-400">
                      {pt.upper_bound.toFixed(2)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Card>
  );
}
