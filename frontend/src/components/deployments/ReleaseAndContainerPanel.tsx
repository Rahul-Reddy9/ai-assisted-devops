import { Check, Copy, ExternalLink, RefreshCw } from "lucide-react";
import { useState } from "react";
import type {
  DeploymentRuntimeMetadata,
  DeploymentsReleasesResponse,
} from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { formatTimestamp } from "../../utils/formatters";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";
import { isValidHttpsUrl } from "./DeploymentStatusBadge";

function CopyValueButton({ label, value }: { label: string; value: string }) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");

  const handleCopy = async () => {
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
        throw new Error("Clipboard unavailable");
      }
      await navigator.clipboard.writeText(value);
      setStatus("copied");
    } catch {
      setStatus("failed");
    }
  };

  return (
    <Button
      variant="ghost"
      onClick={() => void handleCopy()}
      aria-label={`Copy ${label}`}
      className="px-2 py-1 text-xs"
    >
      {status === "copied" ? (
        <>
          <Check className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
          <span className="text-emerald-300">Copied</span>
        </>
      ) : status === "failed" ? (
        <span className="text-rose-300">Copy failed</span>
      ) : (
        <>
          <Copy className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Copy</span>
        </>
      )}
    </Button>
  );
}

export function ReleaseAndContainerPanel({
  runtime,
  releases,
  loading,
  error,
  onRetry,
}: {
  runtime: DeploymentRuntimeMetadata | null;
  releases: DeploymentsReleasesResponse | null;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
}) {
  return (
    <div className="space-y-6">
      <Card className="p-5 space-y-3">
        <h2 className="text-base font-semibold text-slate-100">Runtime & Container Metadata</h2>
        {!runtime ? (
          <Skeleton className="h-20 w-full" />
        ) : (
          <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 text-xs">
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <dt className="text-slate-400">Service / Version</dt>
              <dd className="mt-1 font-mono text-slate-100">
                {runtime.service} v{runtime.version} ({runtime.app_env})
              </dd>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <dt className="text-slate-400">Git Revision</dt>
              <dd className="mt-1 flex items-center justify-between gap-2 font-mono text-slate-100">
                <span className="truncate">{runtime.git_sha || "Unavailable"}</span>
                {runtime.git_sha ? (
                  <CopyValueButton label="Git SHA" value={runtime.git_sha} />
                ) : null}
              </dd>
            </div>
            <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
              <dt className="text-slate-400">Immutable Image Digest</dt>
              <dd className="mt-1 flex items-center justify-between gap-2 font-mono text-slate-100">
                <span className="truncate">{runtime.image_digest || "Unavailable"}</span>
                {runtime.image_digest ? (
                  <CopyValueButton label="image digest" value={runtime.image_digest} />
                ) : null}
              </dd>
            </div>
          </dl>
        )}
      </Card>

      <Card className="p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-slate-100">Published Releases</h2>
            <p className="text-xs text-slate-400">
              GitHub release tags and target commits (never inferred from local version).
            </p>
          </div>
          {releases?.repository ? (
            <span className="font-mono text-xs text-slate-400">{releases.repository}</span>
          ) : null}
        </div>

        {error ? (
          <div className="space-y-2">
            <ErrorAlert {...formatApiErrorMessage(error)} title="Failed to load releases" />
            <Button variant="secondary" onClick={onRetry}>
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              <span>Retry</span>
            </Button>
          </div>
        ) : loading && !releases ? (
          <div className="space-y-2">
            <Skeleton className="h-14 w-full" />
            <Skeleton className="h-14 w-full" />
          </div>
        ) : releases?.source === "unavailable" ? (
          <div
            role="status"
            className="rounded-md border border-amber-500/40 bg-amber-950/30 p-3.5 text-xs text-amber-100"
          >
            <p className="font-semibold">Release data unavailable</p>
            <p className="mt-1 text-amber-200/90">
              {releases.unavailable_reason || "Published release metadata could not be retrieved."}
            </p>
          </div>
        ) : !releases || releases.items.length === 0 ? (
          <EmptyState
            title="No published releases"
            description="No GitHub releases were found for the configured repository."
          />
        ) : (
          <ul className="space-y-3">
            {releases.items.map((rel) => {
              const validUrl = isValidHttpsUrl(rel.html_url);
              return (
                <li
                  key={rel.tag_name}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 p-3.5 text-xs"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-semibold text-slate-100">
                        {rel.tag_name}
                      </span>
                      <span className="text-slate-300">{rel.name}</span>
                      {rel.prerelease ? <Badge variant="warning">Prerelease</Badge> : null}
                      {rel.draft ? <Badge variant="neutral">Draft</Badge> : null}
                    </div>
                    <p className="text-slate-400">
                      Target: <span className="font-mono">{rel.target_commitish || "—"}</span> ·
                      Published:{" "}
                      {rel.published_at ? formatTimestamp(rel.published_at) : "Unpublished"}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <CopyValueButton label={`release tag ${rel.tag_name}`} value={rel.tag_name} />
                    {validUrl ? (
                      <a
                        href={rel.html_url!}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1.5 font-medium text-slate-200 hover:bg-slate-700"
                      >
                        <span>Release</span>
                        <ExternalLink className="h-3 w-3" aria-hidden="true" />
                      </a>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </Card>
    </div>
  );
}
