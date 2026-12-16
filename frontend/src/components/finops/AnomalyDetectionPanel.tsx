import { AlertTriangle, Loader2, RefreshCw } from "lucide-react";
import { type FormEvent, useState } from "react";
import { detectFinOpsAnomalies, getFinOpsAnomalies } from "../../services/finopsApi";
import type { AnomalySeverity, FinOpsAnomaliesResponse } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge, type BadgeVariant } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";

function severityVariant(severity: AnomalySeverity): BadgeVariant {
  switch (severity) {
    case "CRITICAL":
    case "HIGH":
      return "danger";
    case "MEDIUM":
      return "warning";
    case "LOW":
    default:
      return "accent";
  }
}

export function AnomalyDetectionPanel({
  canAnalyze,
  activeDatasetId,
  useSynthetic,
  initialAnomalies,
}: {
  canAnalyze: boolean;
  activeDatasetId: string | null;
  useSynthetic: boolean;
  initialAnomalies: FinOpsAnomaliesResponse | null;
}) {
  const [zScore, setZScore] = useState("2.5");
  const [minObs, setMinObs] = useState("7");
  const [minDelta, setMinDelta] = useState("10");
  const [minPct, setMinPct] = useState("20");
  const [severity, setSeverity] = useState<AnomalySeverity | "">("");

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<FinOpsAnomaliesResponse | null>(initialAnomalies);

  const handleRefresh = async () => {
    if (loading) {
      return;
    }
    setError(null);
    setLoading(true);
    try {
      const res = await getFinOpsAnomalies({
        dataset_id: useSynthetic ? undefined : activeDatasetId || undefined,
        use_synthetic: useSynthetic,
        severity: severity || undefined,
        limit: 50,
      });
      setResult(res);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  const handleDetect = async (event: FormEvent) => {
    event.preventDefault();
    if (!canAnalyze || loading) {
      return;
    }
    setError(null);

    const parsedZ = Number.parseFloat(zScore);
    const parsedObs = Number.parseInt(minObs, 10);
    const parsedDelta = Number.parseFloat(minDelta);
    const parsedPct = Number.parseFloat(minPct);

    if (!Number.isFinite(parsedZ) || parsedZ <= 0 || parsedZ > 20) {
      setError(new Error("Z-score threshold must be between 0.1 and 20."));
      return;
    }
    if (!Number.isInteger(parsedObs) || parsedObs < 2 || parsedObs > 90) {
      setError(new Error("Minimum observation days must be an integer between 2 and 90."));
      return;
    }
    if (!Number.isFinite(parsedDelta) || parsedDelta < 0) {
      setError(new Error("Minimum cost delta must be 0 or greater."));
      return;
    }
    if (!Number.isFinite(parsedPct) || parsedPct < 0) {
      setError(new Error("Minimum percentage increase must be 0 or greater."));
      return;
    }

    setLoading(true);
    try {
      const res = await detectFinOpsAnomalies({
        dataset_id: useSynthetic ? undefined : activeDatasetId || undefined,
        use_synthetic: useSynthetic,
        z_score_threshold: parsedZ,
        min_observations: parsedObs,
        min_absolute_delta: parsedDelta,
        min_percentage_increase: parsedPct,
        severity: severity || undefined,
      });
      setResult(res);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  const display = result ?? initialAnomalies;

  return (
    <Card className="p-5 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Cost Anomaly Detection</h2>
          <p className="text-xs text-slate-400">
            Flags statistical spend surges exceeding Z-score, dollar delta, and percentage thresholds
            relative to historical daily baselines.
          </p>
        </div>
        {display ? (
          <Badge variant={display.source === "synthetic_demo" ? "warning" : "neutral"}>
            Source: {display.source}
          </Badge>
        ) : null}
      </div>

      <form onSubmit={(e) => void handleDetect(e)} className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Z-Score Threshold</span>
            <input
              type="number"
              step="0.1"
              min={0.1}
              max={20}
              value={zScore}
              onChange={(e) => setZScore(e.target.value)}
              disabled={!canAnalyze}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 disabled:opacity-60 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Min Observation Days</span>
            <input
              type="number"
              min={2}
              max={90}
              value={minObs}
              onChange={(e) => setMinObs(e.target.value)}
              disabled={!canAnalyze}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 disabled:opacity-60 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Min Cost Delta</span>
            <input
              type="number"
              step="1"
              min={0}
              value={minDelta}
              onChange={(e) => setMinDelta(e.target.value)}
              disabled={!canAnalyze}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 disabled:opacity-60 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Min % Increase</span>
            <input
              type="number"
              step="5"
              min={0}
              value={minPct}
              onChange={(e) => setMinPct(e.target.value)}
              disabled={!canAnalyze}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 disabled:opacity-60 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Severity Filter</span>
            <select
              value={severity}
              onChange={(e) => setSeverity(e.target.value as AnomalySeverity | "")}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              <option value="">All severities</option>
              <option value="CRITICAL">CRITICAL</option>
              <option value="HIGH">HIGH</option>
              <option value="MEDIUM">MEDIUM</option>
              <option value="LOW">LOW</option>
            </select>
          </label>
        </div>

        <div className="flex flex-wrap gap-2">
          {canAnalyze ? (
            <Button type="submit" variant="primary" isLoading={loading}>
              {loading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  <span>Detecting...</span>
                </>
              ) : (
                <span>Detect Anomalies</span>
              )}
            </Button>
          ) : null}
          <Button variant="secondary" disabled={loading} onClick={() => void handleRefresh()}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            <span>Refresh Anomalies</span>
          </Button>
        </div>
      </form>

      {error ? (
        <ErrorAlert {...formatApiErrorMessage(error)} title="Anomaly detection failed" />
      ) : null}

      {display?.insufficient_data ? (
        <div
          role="status"
          className="flex items-start gap-3 rounded-md border border-amber-500/40 bg-amber-950/30 p-3.5 text-xs text-amber-100"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <p>
            Insufficient historical observation days to establish a reliable spending baseline.
            Import multi-day billing history or use the synthetic demo dataset.
          </p>
        </div>
      ) : null}

      {!display || display.summary.anomalies.length === 0 ? (
        <EmptyState
          title="No cost anomalies detected"
          description="No spending variances exceeded the active statistical thresholds."
        />
      ) : (
        <ul className="space-y-3">
          {display.summary.anomalies.map((anom) => (
            <li
              key={anom.anomaly_id}
              className="space-y-2 rounded-md border border-slate-800 bg-slate-950/60 p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={severityVariant(anom.severity)}>{anom.severity}</Badge>
                  <span className="font-medium text-slate-100">
                    {anom.service_name || "All services"}
                  </span>
                  <span className="font-mono text-xs text-slate-400">{anom.detected_date}</span>
                </div>
                <span className="font-mono text-sm font-semibold text-rose-300">
                  +{anom.currency} {anom.cost_delta.toFixed(2)} ({anom.percentage_increase.toFixed(1)}
                  %)
                </span>
              </div>
              <p className="text-xs text-slate-300">{anom.explanation}</p>
              <p className="font-mono text-[11px] text-slate-400">
                Actual: {anom.currency} {anom.actual_cost.toFixed(2)} · Expected: {anom.currency}{" "}
                {anom.expected_cost.toFixed(2)} · Z-score: {anom.z_score.toFixed(2)} · Baseline
                days: {anom.historical_observation_count}
              </p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
