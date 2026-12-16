import { FileSpreadsheet, Loader2, Upload } from "lucide-react";
import { type ChangeEvent, type FormEvent, useState } from "react";
import { FINOPS_MAX_UPLOAD_BYTES, importFinOpsBilling } from "../../services/finopsApi";
import type { FinOpsImportResponse } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { ErrorAlert } from "../ui/ErrorAlert";

export function BillingImportPanel({
  canAnalyze,
  onImportSuccess,
}: {
  canAnalyze: boolean;
  onImportSuccess: (result: FinOpsImportResponse) => void;
}) {
  const [fileFormat, setFileFormat] = useState<"csv" | "json">("csv");
  const [datasetName, setDatasetName] = useState("");
  const [content, setContent] = useState("");
  const [selectedFilename, setSelectedFilename] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [lastResult, setLastResult] = useState<FinOpsImportResponse | null>(null);

  const handleFileSelected = async (event: ChangeEvent<HTMLInputElement>) => {
    setError(null);
    const file = event.target.files?.[0];
    if (!file) {
      return;
    }
    const lowerName = file.name.toLowerCase();
    if (!lowerName.endsWith(".csv") && !lowerName.endsWith(".json")) {
      setError(new Error("Unsupported file extension. Select a .csv or .json billing file."));
      return;
    }
    if (file.size > FINOPS_MAX_UPLOAD_BYTES) {
      setError(
        new Error(
          `Selected file '${file.name}' (${file.size} bytes) exceeds the ${FINOPS_MAX_UPLOAD_BYTES} byte (2 MiB) limit.`,
        ),
      );
      return;
    }
    try {
      const text = await file.text();
      setSelectedFilename(file.name);
      setFileFormat(lowerName.endsWith(".json") ? "json" : "csv");
      if (!datasetName.trim()) {
        setDatasetName(file.name.replace(/\.(csv|json)$/i, ""));
      }
      setContent(text);
    } catch {
      setError(new Error("Unable to read the selected billing file."));
    }
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canAnalyze || submitting) {
      return;
    }
    setError(null);
    setLastResult(null);

    if (!content.trim()) {
      setError(new Error("Select a .csv/.json file or paste billing data before importing."));
      return;
    }

    setSubmitting(true);
    try {
      const res = await importFinOpsBilling({
        file_format: fileFormat,
        content,
        dataset_name: datasetName.trim() || undefined,
      });
      setLastResult(res);
      onImportSuccess(res);
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card className="p-5">
      <div className="mb-4 space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold text-slate-100">Billing Data Import</h2>
          <Badge variant="neutral">Max 2 MiB · 10,000 records</Badge>
        </div>
        <p className="text-xs text-slate-400">
          Import normalized CSV or JSON cloud billing records. Imported datasets are held in bounded
          in-memory storage on the API server and do not persist across backend restarts.
        </p>
      </div>

      {!canAnalyze ? (
        <div
          role="status"
          className="rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300"
        >
          Your account has read-only FinOps access (<code className="text-slate-200">finops:read</code>
          ). Importing billing data requires <code className="text-slate-200">finops:analyze</code>.
        </div>
      ) : (
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Format</span>
              <select
                value={fileFormat}
                onChange={(e) => setFileFormat(e.target.value as "csv" | "json")}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="csv">CSV</option>
                <option value="json">JSON</option>
              </select>
            </label>
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Dataset Name (optional)</span>
              <input
                type="text"
                value={datasetName}
                onChange={(e) => setDatasetName(e.target.value)}
                placeholder="december-aws-billing"
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Load from File (.csv / .json)</span>
              <input
                type="file"
                accept=".csv,.json"
                onChange={(e) => void handleFileSelected(e)}
                className="block w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-200 file:mr-2 file:rounded file:border-0 file:bg-slate-800 file:px-2.5 file:py-1 file:text-xs file:font-medium file:text-slate-100 hover:file:bg-slate-700"
              />
            </label>
          </div>

          {selectedFilename ? (
            <p className="flex items-center gap-1.5 text-xs text-slate-300">
              <FileSpreadsheet className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
              <span>Loaded file ready to import: {selectedFilename}</span>
            </p>
          ) : null}

          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Billing Payload</span>
            <textarea
              rows={6}
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder="Paste CSV or JSON billing records, or choose a file above..."
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </label>

          <Button type="submit" variant="primary" isLoading={submitting}>
            {submitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                <span>Importing billing data...</span>
              </>
            ) : (
              <>
                <Upload className="h-4 w-4" aria-hidden="true" />
                <span>Import Billing Data</span>
              </>
            )}
          </Button>
        </form>
      )}

      {error ? (
        <ErrorAlert
          className="mt-4"
          {...formatApiErrorMessage(error)}
          title="Billing import failed"
        />
      ) : null}

      {lastResult ? (
        <div
          role="status"
          className="mt-4 space-y-1 rounded-md border border-emerald-500/30 bg-emerald-950/20 p-3 text-xs text-emerald-100"
        >
          <p className="font-semibold">
            Imported {lastResult.dataset.record_count} records ({lastResult.dataset.detected_schema}
            )
          </p>
          <p className="font-mono text-emerald-200/90">
            Dataset ID: {lastResult.dataset.dataset_id} · Currency: {lastResult.dataset.currency}
          </p>
        </div>
      ) : null}
    </Card>
  );
}
