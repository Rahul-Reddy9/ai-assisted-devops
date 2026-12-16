import { Loader2, Play, RefreshCw } from "lucide-react";
import { type FormEvent, useState } from "react";
import { analyzeFinOpsCosts, getFinOpsSummary } from "../../services/finopsApi";
import type { CloudProvider, FinOpsSummaryResponse } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";

export function CostAnalysisPanel({
  canAnalyze,
  activeDatasetId,
  useSynthetic,
  initialSummary,
}: {
  canAnalyze: boolean;
  activeDatasetId: string | null;
  useSynthetic: boolean;
  initialSummary: FinOpsSummaryResponse | null;
}) {
  const [provider, setProvider] = useState<CloudProvider | "">("");
  const [accountId, setAccountId] = useState("");
  const [serviceName, setServiceName] = useState("");
  const [region, setRegion] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<FinOpsSummaryResponse | null>(initialSummary);

  const executeQuery = async (usePost: boolean) => {
    if (loading) {
      return;
    }
    setError(null);
    if (startDate && endDate && startDate > endDate) {
      setError(new Error("Start date must not be later than end date."));
      return;
    }

    setLoading(true);
    try {
      const filters = {
        dataset_id: useSynthetic ? undefined : activeDatasetId || undefined,
        use_synthetic: useSynthetic,
        provider: provider || undefined,
        account_id: accountId.trim() || undefined,
        service_name: serviceName.trim() || undefined,
        region: region.trim() || undefined,
        start_date: startDate || undefined,
        end_date: endDate || undefined,
      };
      const res =
        usePost && canAnalyze
          ? await analyzeFinOpsCosts(filters)
          : await getFinOpsSummary(filters);
      setResult(res);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    void executeQuery(canAnalyze);
  };

  const display = result ?? initialSummary;

  return (
    <Card className="p-5 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Cost Analysis</h2>
          <p className="text-xs text-slate-400">
            Filter spend across cloud provider, account, service, region, and date window.
          </p>
        </div>
        {display ? (
          <Badge variant={display.source === "synthetic_demo" ? "warning" : "neutral"}>
            Source: {display.source}
          </Badge>
        ) : null}
      </div>

      <form onSubmit={handleSubmit} className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Provider</span>
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value as CloudProvider | "")}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              <option value="">All providers</option>
              <option value="aws">AWS</option>
              <option value="azure">Azure</option>
              <option value="gcp">GCP</option>
              <option value="kubernetes">Kubernetes</option>
              <option value="custom">Custom</option>
            </select>
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Account ID</span>
            <input
              type="text"
              value={accountId}
              onChange={(e) => setAccountId(e.target.value)}
              placeholder="111122223333"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Service</span>
            <input
              type="text"
              value={serviceName}
              onChange={(e) => setServiceName(e.target.value)}
              placeholder="AmazonEC2"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Region</span>
            <input
              type="text"
              value={region}
              onChange={(e) => setRegion(e.target.value)}
              placeholder="us-east-1"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Start Date</span>
            <input
              type="date"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">End Date</span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" isLoading={loading}>
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                <span>Analyzing...</span>
              </>
            ) : (
              <>
                <Play className="h-4 w-4" aria-hidden="true" />
                <span>{canAnalyze ? "Run Analysis" : "Filter Summary"}</span>
              </>
            )}
          </Button>
          <Button
            variant="secondary"
            disabled={loading}
            onClick={() => void executeQuery(false)}
          >
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            <span>Refresh Summary</span>
          </Button>
        </div>
      </form>

      {error ? (
        <ErrorAlert {...formatApiErrorMessage(error)} title="Cost analysis failed" />
      ) : null}

      {!display || display.summary.total_records === 0 ? (
        <EmptyState
          title="No matching cost records"
          description="No billing records matched the current dataset and filter selection."
        />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-4">
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">Net Total</p>
              <p className="mt-1 font-mono text-lg font-semibold text-slate-100">
                {display.summary.currency} {display.summary.total_cost.toFixed(2)}
              </p>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">Gross Spend</p>
              <p className="mt-1 font-mono text-lg font-semibold text-slate-100">
                {display.summary.currency} {display.summary.gross_cost.toFixed(2)}
              </p>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">Credits / Refunds</p>
              <p className="mt-1 font-mono text-lg font-semibold text-emerald-300">
                {display.summary.currency} {display.summary.credit_cost.toFixed(2)}
              </p>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-xs text-slate-400">Matched Records</p>
              <p className="mt-1 font-mono text-lg font-semibold text-slate-100">
                {display.summary.total_records}
              </p>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-slate-800 text-xs text-slate-400">
                  <th className="py-2 pr-4 font-medium">Service</th>
                  <th className="py-2 text-right font-medium">Cost ({display.summary.currency})</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {Object.entries(display.summary.service_costs)
                  .sort((a, b) => b[1] - a[1])
                  .map(([svc, cost]) => (
                    <tr key={svc}>
                      <td className="py-2 pr-4 text-slate-200">{svc}</td>
                      <td className="py-2 text-right font-mono text-slate-100">
                        {cost.toFixed(2)}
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
