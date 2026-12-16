import { Database, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { AnomalyDetectionPanel } from "../components/finops/AnomalyDetectionPanel";
import { BillingImportPanel } from "../components/finops/BillingImportPanel";
import { CostAnalysisPanel } from "../components/finops/CostAnalysisPanel";
import { FinOpsOverview } from "../components/finops/FinOpsOverview";
import { ForecastPanel } from "../components/finops/ForecastPanel";
import { RecommendationsPanel } from "../components/finops/RecommendationsPanel";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { ErrorAlert } from "../components/ui/ErrorAlert";
import { PageHeader } from "../components/ui/PageHeader";
import { useAuth } from "../hooks/useAuth";
import {
  getFinOpsAnomalies,
  getFinOpsForecast,
  getFinOpsRecommendations,
  getFinOpsSummary,
} from "../services/finopsApi";
import type {
  FinOpsAnomaliesResponse,
  FinOpsForecastResponse,
  FinOpsImportResponse,
  FinOpsRecommendationsResponse,
  FinOpsSummaryResponse,
} from "../types/api";
import { hasPermission } from "../utils/permissions";

type FinOpsTab = "overview" | "import" | "analysis" | "anomalies" | "forecast" | "recommendations";

const FINOPS_TABS: readonly { id: FinOpsTab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "import", label: "Billing Import" },
  { id: "analysis", label: "Cost Analysis" },
  { id: "anomalies", label: "Anomaly Detection" },
  { id: "forecast", label: "Forecast" },
  { id: "recommendations", label: "Recommendations" },
];

export function FinOpsPage() {
  const { session } = useAuth();
  const user = session?.user ?? null;
  const canRead = hasPermission(user, "finops:read");
  const canAnalyze = hasPermission(user, "finops:analyze");

  const [activeTab, setActiveTab] = useState<FinOpsTab>("overview");
  const [activeDatasetId, setActiveDatasetId] = useState<string | null>(null);
  const [useSynthetic, setUseSynthetic] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [summary, setSummary] = useState<FinOpsSummaryResponse | null>(null);
  const [anomalies, setAnomalies] = useState<FinOpsAnomaliesResponse | null>(null);
  const [forecast, setForecast] = useState<FinOpsForecastResponse | null>(null);
  const [recommendations, setRecommendations] = useState<FinOpsRecommendationsResponse | null>(null);

  const loadSeq = useRef(0);

  const loadDashboard = useCallback(async () => {
    if (!canRead) {
      setLoading(false);
      return;
    }
    const seq = ++loadSeq.current;
    setLoading(true);
    setError(null);

    const dsArg = useSynthetic ? undefined : activeDatasetId || undefined;
    const [sumRes, anomRes, fcRes, recRes] = await Promise.allSettled([
      getFinOpsSummary({ dataset_id: dsArg, use_synthetic: useSynthetic }),
      getFinOpsAnomalies({ dataset_id: dsArg, use_synthetic: useSynthetic, limit: 50 }),
      getFinOpsForecast({ dataset_id: dsArg, use_synthetic: useSynthetic, horizon_days: 30 }),
      getFinOpsRecommendations({ use_synthetic: useSynthetic, limit: 50 }),
    ]);

    if (seq !== loadSeq.current) {
      return;
    }

    if (sumRes.status === "fulfilled") {
      setSummary(sumRes.value);
    } else {
      setSummary(null);
      setError(sumRes.reason);
    }
    setAnomalies(anomRes.status === "fulfilled" ? anomRes.value : null);
    setForecast(fcRes.status === "fulfilled" ? fcRes.value : null);
    setRecommendations(recRes.status === "fulfilled" ? recRes.value : null);
    setLoading(false);
  }, [activeDatasetId, canRead, useSynthetic]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const handleImportSuccess = (imported: FinOpsImportResponse) => {
    setUseSynthetic(false);
    setActiveDatasetId(imported.dataset.dataset_id);
    setActiveTab("overview");
  };

  if (!canRead) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="FinOps"
          description="Cloud cost analysis, anomaly detection, spend forecasting, and optimization."
        />
        <ErrorAlert
          title="Insufficient permissions"
          message="Your account does not include the finops:read permission required to view FinOps data."
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="FinOps"
        description="Analyze cloud expenditure, detect cost anomalies, project spend, and review advisory optimizations."
        badge={!canAnalyze ? <Badge variant="neutral">Read-only access</Badge> : undefined}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant={useSynthetic ? "primary" : "secondary"}
              onClick={() => setUseSynthetic((prev) => !prev)}
            >
              <Database className="h-4 w-4" aria-hidden="true" />
              <span>{useSynthetic ? "Using Synthetic Demo" : "Load Synthetic Demo"}</span>
            </Button>
            <Button variant="secondary" disabled={loading} onClick={() => void loadDashboard()}>
              <RefreshCw
                className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
                aria-hidden="true"
              />
              <span>Refresh</span>
            </Button>
          </div>
        }
      />

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/60 px-4 py-2.5 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-slate-400">Active Dataset:</span>
          {useSynthetic ? (
            <Badge variant="warning">synthetic_demo (Sample Data)</Badge>
          ) : activeDatasetId || summary?.dataset_id ? (
            <Badge variant="success">
              imported · {activeDatasetId || summary?.dataset_id}
            </Badge>
          ) : (
            <Badge variant="neutral">None loaded (empty)</Badge>
          )}
        </div>
        {useSynthetic ? (
          <span className="text-amber-300/90">
            Displaying labeled synthetic demo data — not real cloud billing records.
          </span>
        ) : null}
      </div>

      <div
        role="tablist"
        aria-label="FinOps sections"
        className="flex flex-wrap gap-1 rounded-lg border border-slate-800 bg-slate-900/70 p-1"
      >
        {FINOPS_TABS.map((tab) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => setActiveTab(tab.id)}
              className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                selected
                  ? "bg-indigo-600 text-white"
                  : "text-slate-300 hover:bg-slate-800 hover:text-slate-100"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {activeTab === "overview" ? (
        <FinOpsOverview
          summary={summary}
          anomalies={anomalies}
          forecast={forecast}
          recommendations={recommendations}
          loading={loading}
          error={error}
          onRetry={() => void loadDashboard()}
          onNavigateTab={setActiveTab}
        />
      ) : null}

      {activeTab === "import" ? (
        <BillingImportPanel canAnalyze={canAnalyze} onImportSuccess={handleImportSuccess} />
      ) : null}

      {activeTab === "analysis" ? (
        <CostAnalysisPanel
          canAnalyze={canAnalyze}
          activeDatasetId={activeDatasetId || summary?.dataset_id || null}
          useSynthetic={useSynthetic}
          initialSummary={summary}
        />
      ) : null}

      {activeTab === "anomalies" ? (
        <AnomalyDetectionPanel
          canAnalyze={canAnalyze}
          activeDatasetId={activeDatasetId || summary?.dataset_id || null}
          useSynthetic={useSynthetic}
          initialAnomalies={anomalies}
        />
      ) : null}

      {activeTab === "forecast" ? (
        <ForecastPanel
          activeDatasetId={activeDatasetId || summary?.dataset_id || null}
          useSynthetic={useSynthetic}
          initialForecast={forecast}
        />
      ) : null}

      {activeTab === "recommendations" ? (
        <RecommendationsPanel
          useSynthetic={useSynthetic}
          initialRecommendations={recommendations}
        />
      ) : null}
    </div>
  );
}
