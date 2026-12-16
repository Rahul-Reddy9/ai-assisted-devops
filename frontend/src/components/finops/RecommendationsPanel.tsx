import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { getFinOpsRecommendations } from "../../services/finopsApi";
import type { FinOpsRecommendationsResponse, OptimizationRisk } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge, type BadgeVariant } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";

function riskVariant(risk: OptimizationRisk): BadgeVariant {
  switch (risk) {
    case "HIGH":
      return "danger";
    case "MEDIUM":
      return "warning";
    case "LOW":
    default:
      return "success";
  }
}

export function RecommendationsPanel({
  useSynthetic,
  initialRecommendations,
}: {
  useSynthetic: boolean;
  initialRecommendations: FinOpsRecommendationsResponse | null;
}) {
  const [riskLimit, setRiskLimit] = useState<OptimizationRisk | "">("");
  const [minSavings, setMinSavings] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<FinOpsRecommendationsResponse | null>(
    initialRecommendations,
  );

  const handleRefresh = async () => {
    if (loading) {
      return;
    }
    setError(null);
    const parsedMin = minSavings.trim() ? Number.parseFloat(minSavings) : undefined;
    if (parsedMin !== undefined && (!Number.isFinite(parsedMin) || parsedMin < 0)) {
      setError(new Error("Minimum monthly savings must be 0 or greater."));
      return;
    }

    setLoading(true);
    try {
      const res = await getFinOpsRecommendations({
        use_synthetic: useSynthetic,
        risk_limit: riskLimit || undefined,
        min_savings: parsedMin,
        limit: 50,
      });
      setResult(res);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  const display = result ?? initialRecommendations;
  const recs = display?.summary.recommendations ?? [];

  return (
    <Card className="p-5 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Optimization Recommendations</h2>
          <p className="text-xs text-slate-400">
            Advisory rightsizing and cleanup opportunities. Recommendations are read-only and never
            modify cloud resources automatically.
          </p>
        </div>
        {display ? (
          <Badge variant={display.source === "synthetic_demo" ? "warning" : "neutral"}>
            Source: {display.source}
          </Badge>
        ) : null}
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Max Risk</span>
          <select
            value={riskLimit}
            onChange={(e) => setRiskLimit(e.target.value as OptimizationRisk | "")}
            className="rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">All risk levels</option>
            <option value="LOW">LOW</option>
            <option value="MEDIUM">MEDIUM</option>
            <option value="HIGH">HIGH</option>
          </select>
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Min Monthly Savings</span>
          <input
            type="number"
            min={0}
            step="5"
            value={minSavings}
            onChange={(e) => setMinSavings(e.target.value)}
            placeholder="0"
            className="w-40 rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
        </label>
        <Button variant="secondary" isLoading={loading} onClick={() => void handleRefresh()}>
          <RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} aria-hidden="true" />
          <span>Refresh Recommendations</span>
        </Button>
      </div>

      {error ? (
        <ErrorAlert {...formatApiErrorMessage(error)} title="Failed to load recommendations" />
      ) : null}

      {display && !display.inventory_available ? (
        <EmptyState
          title="Resource inventory & utilization unavailable"
          description="Billing records alone do not contain CPU, memory, or storage utilization telemetry. Enable the Synthetic Demo toggle to inspect example recommendations."
        />
      ) : recs.length === 0 ? (
        <EmptyState
          title="No recommendations matched"
          description="No optimization opportunities matched the active risk or minimum savings filters."
        />
      ) : (
        <ul className="space-y-3">
          {recs.map((rec) => (
            <li
              key={rec.recommendation_id}
              className="space-y-2 rounded-md border border-slate-800 bg-slate-950/60 p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="accent">{rec.action}</Badge>
                  <Badge variant={riskVariant(rec.risk)}>{rec.risk} RISK</Badge>
                  <span className="font-medium text-slate-100">{rec.service_name}</span>
                  <span className="font-mono text-xs text-slate-400">{rec.resource_id}</span>
                </div>
                <span className="font-mono text-sm font-semibold text-emerald-300">
                  Est. {rec.currency} {rec.estimated_monthly_savings.toFixed(2)}/mo
                </span>
              </div>
              {rec.recommended_specs ? (
                <p className="font-mono text-xs text-indigo-300">
                  Proposed change: {rec.recommended_specs}
                </p>
              ) : null}
              <p className="text-xs text-slate-300">{rec.evidence.join(" · ")}</p>
              <p className="font-mono text-[11px] text-slate-400">
                Current: {rec.currency} {rec.current_cost_monthly.toFixed(2)}/mo → Projected:{" "}
                {rec.currency} {rec.projected_cost_monthly.toFixed(2)}/mo · Confidence:{" "}
                {(rec.confidence_score * 100).toFixed(0)}%
              </p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
