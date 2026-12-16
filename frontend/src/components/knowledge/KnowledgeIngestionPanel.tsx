import { FileText, Loader2, Upload } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import {
  DEFAULT_KNOWLEDGE_COLLECTION,
  getKnowledgeJobStatus,
  ingestKnowledgeText,
  uploadKnowledgeDocument,
} from "../../services/knowledgeApi";
import type {
  JobResponse,
  KnowledgeDuplicatePolicy,
  KnowledgeIngestionResponse,
} from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge, type BadgeVariant } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { ErrorAlert } from "../ui/ErrorAlert";

type IngestMode = "upload" | "text";

function jobStatusVariant(status: JobResponse["status"]): BadgeVariant {
  switch (status) {
    case "succeeded":
      return "success";
    case "failed":
    case "cancelled":
      return "danger";
    case "running":
      return "accent";
    case "queued":
    default:
      return "warning";
  }
}

export function KnowledgeIngestionPanel({
  canWrite,
  defaultCollection = DEFAULT_KNOWLEDGE_COLLECTION,
  onIngestionComplete,
}: {
  canWrite: boolean;
  defaultCollection?: string;
  onIngestionComplete: () => void;
}) {
  const [mode, setMode] = useState<IngestMode>("text");
  const [collection, setCollection] = useState(defaultCollection);
  const [displayName, setDisplayName] = useState("");
  const [onDuplicate, setOnDuplicate] = useState<KnowledgeDuplicatePolicy>("skip");
  const [runAsync, setRunAsync] = useState(true);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [filename, setFilename] = useState("runbook.md");
  const [fileFormat, setFileFormat] = useState<"markdown" | "text" | "json" | "yaml">("markdown");
  const [content, setContent] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [ingestionResult, setIngestionResult] = useState<KnowledgeIngestionResponse | null>(null);
  const [job, setJob] = useState<JobResponse | null>(null);
  const [jobError, setJobError] = useState<unknown>(null);

  useEffect(() => {
    if (!job || (job.status !== "queued" && job.status !== "running")) {
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void getKnowledgeJobStatus(job.id, controller.signal)
        .then((updated) => {
          setJob(updated);
          if (updated.status === "succeeded" || updated.status === "failed") {
            onIngestionComplete();
          }
        })
        .catch((err) => {
          if (err instanceof DOMException && err.name === "AbortError") {
            return;
          }
          setJobError(err);
        });
    }, 1500);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [job, onIngestionComplete]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canWrite || submitting) {
      return;
    }

    setError(null);
    setJobError(null);
    setIngestionResult(null);
    setJob(null);

    const targetCollection = collection.trim() || DEFAULT_KNOWLEDGE_COLLECTION;
    const trimmedDisplay = displayName.trim();

    if (mode === "upload") {
      if (!selectedFile) {
        setError(new Error("Select a document file (.md, .txt, .pdf, .json, .yaml) to upload."));
        return;
      }
    } else {
      if (!filename.trim()) {
        setError(new Error("Enter a filename such as runbook.md."));
        return;
      }
      if (!content.trim()) {
        setError(new Error("Enter document content to ingest."));
        return;
      }
    }

    setSubmitting(true);
    try {
      const result =
        mode === "upload" && selectedFile
          ? await uploadKnowledgeDocument({
              file: selectedFile,
              collection: targetCollection,
              display_name: trimmedDisplay || undefined,
              on_duplicate: onDuplicate,
              run_async: runAsync,
            })
          : await ingestKnowledgeText({
              filename: filename.trim(),
              content,
              file_format: fileFormat,
              collection: targetCollection,
              display_name: trimmedDisplay || undefined,
              on_duplicate: onDuplicate,
              run_async: runAsync,
            });

      setIngestionResult(result);
      if (result.job_id) {
        try {
          const initialJob = await getKnowledgeJobStatus(result.job_id);
          setJob(initialJob);
        } catch (err) {
          setJobError(err);
        }
      }
      onIngestionComplete();
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card className="p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Ingest Knowledge</h2>
          <p className="text-xs text-slate-400">
            Upload files or ingest structured text into a scoped vector collection.
          </p>
        </div>
        <div role="tablist" aria-label="Ingestion mode" className="flex gap-1 rounded-md bg-slate-950/70 p-1">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "text"}
            onClick={() => setMode("text")}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              mode === "text"
                ? "bg-indigo-600 text-white"
                : "text-slate-300 hover:bg-slate-800 hover:text-slate-100"
            }`}
          >
            <FileText className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Text</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "upload"}
            onClick={() => setMode("upload")}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              mode === "upload"
                ? "bg-indigo-600 text-white"
                : "text-slate-300 hover:bg-slate-800 hover:text-slate-100"
            }`}
          >
            <Upload className="h-3.5 w-3.5" aria-hidden="true" />
            <span>File Upload</span>
          </button>
        </div>
      </div>

      {!canWrite ? (
        <div
          role="status"
          className="rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300"
        >
          Your account has read-only knowledge access (<code className="text-slate-200">knowledge:read</code>).
          Document upload and text ingestion require <code className="text-slate-200">knowledge:write</code>.
        </div>
      ) : (
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Collection</span>
              <input
                type="text"
                value={collection}
                onChange={(e) => setCollection(e.target.value)}
                placeholder={DEFAULT_KNOWLEDGE_COLLECTION}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Display Name (optional)</span>
              <input
                type="text"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                placeholder="Kubernetes Runbook"
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">On Duplicate</span>
              <select
                value={onDuplicate}
                onChange={(e) => setOnDuplicate(e.target.value as KnowledgeDuplicatePolicy)}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="skip">Skip duplicate</option>
                <option value="conflict">Reject conflict (409)</option>
              </select>
            </label>
            <label className="flex items-end gap-2 pb-2 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={runAsync}
                onChange={(e) => setRunAsync(e.target.checked)}
                className="h-4 w-4 rounded border-slate-700 bg-slate-950 text-indigo-600 focus:ring-indigo-500"
              />
              <span>Queue asynchronously</span>
            </label>
          </div>

          {mode === "upload" ? (
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Document File</span>
              <input
                type="file"
                accept=".md,.markdown,.txt,.pdf,.json,.yaml,.yml"
                onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
                className="block w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200 file:mr-3 file:rounded file:border-0 file:bg-slate-800 file:px-3 file:py-1 file:text-xs file:font-medium file:text-slate-100 hover:file:bg-slate-700"
              />
            </label>
          ) : (
            <div className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="block space-y-1 text-xs">
                  <span className="font-medium text-slate-300">Filename</span>
                  <input
                    type="text"
                    value={filename}
                    onChange={(e) => setFilename(e.target.value)}
                    placeholder="runbook.md"
                    className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
                  />
                </label>
                <label className="block space-y-1 text-xs">
                  <span className="font-medium text-slate-300">Format</span>
                  <select
                    value={fileFormat}
                    onChange={(e) =>
                      setFileFormat(e.target.value as "markdown" | "text" | "json" | "yaml")
                    }
                    className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
                  >
                    <option value="markdown">Markdown</option>
                    <option value="text">Plain Text</option>
                    <option value="json">JSON</option>
                    <option value="yaml">YAML</option>
                  </select>
                </label>
              </div>
              <label className="block space-y-1 text-xs">
                <span className="font-medium text-slate-300">Content</span>
                <textarea
                  rows={4}
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  placeholder="Paste runbook steps, architecture notes, or incident playbooks..."
                  className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </label>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" variant="primary" isLoading={submitting}>
              {submitting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  <span>Submitting...</span>
                </>
              ) : mode === "upload" ? (
                <span>Upload Document</span>
              ) : (
                <span>Ingest Text</span>
              )}
            </Button>
          </div>
        </form>
      )}

      {error ? (
        <ErrorAlert className="mt-4" {...formatApiErrorMessage(error)} title="Ingestion failed" />
      ) : null}

      {ingestionResult ? (
        <div
          role="status"
          className="mt-4 space-y-2 rounded-md border border-slate-800 bg-slate-950/70 p-3 text-xs text-slate-200"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">Ingestion Outcome:</span>
            <Badge
              variant={
                ingestionResult.status === "READY"
                  ? "success"
                  : ingestionResult.status === "QUEUED"
                    ? "accent"
                    : "neutral"
              }
            >
              {ingestionResult.status}
            </Badge>
            {ingestionResult.duplicate ? <Badge variant="warning">Duplicate skipped</Badge> : null}
            <span className="font-mono text-slate-400">
              {ingestionResult.document.document_id}
            </span>
          </div>

          {job ? (
            <div className="flex flex-wrap items-center gap-2 border-t border-slate-800 pt-2">
              <span className="text-slate-400">Job</span>
              <span className="font-mono text-slate-300">{job.id}</span>
              <Badge variant={jobStatusVariant(job.status)}>{job.status}</Badge>
              {job.error_message ? (
                <span className="text-rose-300">{job.error_message}</span>
              ) : null}
            </div>
          ) : null}

          {jobError ? (
            <ErrorAlert {...formatApiErrorMessage(jobError)} title="Job status check failed" />
          ) : null}
        </div>
      ) : null}
    </Card>
  );
}
