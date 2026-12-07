import { ArrowLeft, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import type { FormattedSliceError, SliceState } from "../../hooks/asyncSlice";
import type { IncidentMutationAction } from "../../hooks/useIncidentDetail";
import { isValidIncidentId } from "../../services/incidentsApi";
import type {
  IncidentDetailResponse,
  IncidentEvidenceResponse,
  IncidentRootCauseHypothesis,
  IncidentStatus,
  UserProfile,
} from "../../types/api";
import { formatPercent, formatTimestampWithDate } from "../../utils/formatters";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { ErrorAlert } from "../ui/ErrorAlert";
import { PageHeader } from "../ui/PageHeader";
import { Skeleton } from "../ui/Skeleton";
import {
  IncidentRiskBadge,
  IncidentSeverityBadge,
  IncidentStatusBadge,
} from "./IncidentBadges";
import { CATEGORY_LABELS, SOURCE_LABELS } from "./incidentLabels";
import { IncidentEvidenceSection } from "./IncidentEvidenceSection";
import { IncidentLifecycleActions } from "./IncidentLifecycleActions";

interface IncidentDetailViewProps {
  incidentId: string | undefined;
  fromSearch?: string;
  backTo: string;
  user: UserProfile | null;
  detail: SliceState<IncidentDetailResponse>;
  evidence: SliceState<IncidentEvidenceResponse>;
  evidenceLimit: number;
  evidenceOffset: number;
  onEvidenceOffsetChange: (offset: number) => void;
  onRefreshDetail: () => void;
  onRefreshEvidence: () => void;
  activeAction: IncidentMutationAction | null;
  actionNotice: string | null;
  actionError: FormattedSliceError | null;
  onAcknowledge: (note?: string) => Promise<boolean>;
  onUpdateStatus: (status: IncidentStatus, note?: string) => Promise<boolean>;
  onResolve: (resolutionSummary?: string) => Promise<boolean>;
}

function HypothesisCard({
  hypothesis,
  heading,
  headingLevel = "h3",
}: {
  hypothesis: IncidentRootCauseHypothesis;
  heading: string;
  headingLevel?: "h3" | "h4";
}) {
  const HeadingTag = headingLevel;
  return (
    <div className="space-y-3 rounded-md border border-slate-800 bg-slate-950/60 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-slate-400">{heading}</p>
          <HeadingTag className="mt-0.5 text-sm font-semibold text-slate-100">
            {hypothesis.title}
          </HeadingTag>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="accent">
            Confidence {formatPercent(hypothesis.confidence * 100, "0%", 0)}
          </Badge>
          <Badge variant="neutral">{hypothesis.tier}</Badge>
          {hypothesis.is_confirmed && <Badge variant="success">Confirmed</Badge>}
          {hypothesis.is_unsupported && <Badge variant="warning">Unsupported</Badge>}
        </div>
      </div>

      <p className="text-sm text-slate-300">{hypothesis.description}</p>

      {hypothesis.supporting_evidence.length > 0 && (
        <div>
          <p className="text-xs font-medium text-emerald-300">Supporting Evidence</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-slate-300">
            {hypothesis.supporting_evidence.map((item, idx) => (
              <li key={idx}>{item}</li>
            ))}
          </ul>
        </div>
      )}

      {hypothesis.inferred_explanations.length > 0 && (
        <div>
          <p className="text-xs font-medium text-indigo-300">Inferred Explanations</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-slate-300">
            {hypothesis.inferred_explanations.map((item, idx) => (
              <li key={idx}>{item}</li>
            ))}
          </ul>
        </div>
      )}

      {hypothesis.contradicting_evidence.length > 0 && (
        <div>
          <p className="text-xs font-medium text-amber-300">Contradicting Evidence</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-slate-300">
            {hypothesis.contradicting_evidence.map((item, idx) => (
              <li key={idx}>{item}</li>
            ))}
          </ul>
        </div>
      )}

      {hypothesis.evidence_refs.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 pt-1">
          <span className="text-xs text-slate-400">Refs:</span>
          {hypothesis.evidence_refs.map((ref) => (
            <span
              key={ref}
              className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] text-slate-300"
            >
              {ref}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export function IncidentDetailView({
  incidentId,
  fromSearch = "",
  backTo,
  user,
  detail,
  evidence,
  evidenceLimit,
  evidenceOffset,
  onEvidenceOffsetChange,
  onRefreshDetail,
  onRefreshEvidence,
  activeAction,
  actionNotice,
  actionError,
  onAcknowledge,
  onUpdateStatus,
  onResolve,
}: IncidentDetailViewProps) {
  const inc = detail.data;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          to={backTo}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-800"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Back to Incidents</span>
        </Link>

        <Button
          variant="secondary"
          disabled={detail.loading || activeAction !== null}
          onClick={() => {
            onRefreshDetail();
            onRefreshEvidence();
          }}
        >
          <RefreshCw
            className={detail.loading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
            aria-hidden="true"
          />
          <span>Refresh</span>
        </Button>
      </div>

      <PageHeader
        title={inc ? inc.title : `Incident ${incidentId ?? ""}`}
        description={
          inc
            ? inc.description
            : "Inspect root-cause analysis, correlated evidence, timeline, and lifecycle history."
        }
        badge={
          inc ? (
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="neutral" className="font-mono">
                {inc.incident_id}
              </Badge>
              <Badge variant="neutral" className="font-mono">
                v{inc.version}
              </Badge>
              <IncidentSeverityBadge severity={inc.severity} />
              <IncidentStatusBadge status={inc.status} />
            </div>
          ) : undefined
        }
      />

      {detail.error && (
        <div className="space-y-3">
          <ErrorAlert
            title={detail.error.title}
            message={detail.error.message}
            code={detail.error.code}
            requestId={detail.error.requestId}
          />
          <Button variant="secondary" onClick={onRefreshDetail}>
            Retry
          </Button>
        </div>
      )}

      {detail.loading && !inc ? (
        <Card className="space-y-3 p-5">
          <div role="status" aria-live="polite" aria-label="Loading incident details" className="space-y-3">
            <Skeleton className="h-6 w-1/2" />
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        </Card>
      ) : inc ? (
        <>
          {/* Summary & Timestamps */}
          <Card className="space-y-4 p-5">
            <h2 className="text-base font-semibold text-slate-100">Incident Summary</h2>
            <dl className="grid gap-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
              <div>
                <dt className="text-slate-400">Category</dt>
                <dd className="mt-1 font-medium text-slate-200">
                  {CATEGORY_LABELS[inc.category]}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Sources</dt>
                <dd className="mt-1 flex flex-wrap gap-1">
                  {inc.sources.length > 0 ? (
                    inc.sources.map((src) => (
                      <Badge key={src} variant="neutral">
                        {SOURCE_LABELS[src]}
                      </Badge>
                    ))
                  ) : (
                    <span className="text-slate-500">None</span>
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Components Affected</dt>
                <dd className="mt-1 font-mono text-slate-200">
                  {inc.components_affected.length > 0
                    ? inc.components_affected.join(", ")
                    : "None"}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Detected / Created</dt>
                <dd className="mt-1 font-mono text-slate-200">
                  {formatTimestampWithDate(inc.detected_at)}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Last Updated</dt>
                <dd className="mt-1 font-mono text-slate-200">
                  {formatTimestampWithDate(inc.updated_at)}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Acknowledged</dt>
                <dd className="mt-1 text-slate-200">
                  {inc.acknowledged_at
                    ? `${inc.acknowledged_by ?? "operator"} · ${formatTimestampWithDate(inc.acknowledged_at)}`
                    : "Not acknowledged"}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Resolved</dt>
                <dd className="mt-1 text-slate-200">
                  {inc.resolved_at
                    ? `${inc.resolved_by ?? "operator"} · ${formatTimestampWithDate(inc.resolved_at)}`
                    : "Not resolved"}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Closed</dt>
                <dd className="mt-1 text-slate-200">
                  {inc.closed_at
                    ? `${inc.closed_by ?? "operator"} · ${formatTimestampWithDate(inc.closed_at)}`
                    : "Open / Active"}
                </dd>
              </div>
            </dl>

            {inc.resolution_notes && (
              <div className="rounded-md border border-slate-800 bg-slate-950/70 p-3 text-xs">
                <p className="font-medium text-slate-300">Resolution Notes</p>
                <p className="mt-1 whitespace-pre-wrap text-slate-200">{inc.resolution_notes}</p>
              </div>
            )}
          </Card>

          {/* RBAC Lifecycle Actions */}
          <IncidentLifecycleActions
            incident={inc}
            user={user}
            activeAction={activeAction}
            actionNotice={actionNotice}
            actionError={actionError}
            onAcknowledge={onAcknowledge}
            onUpdateStatus={onUpdateStatus}
            onResolve={onResolve}
          />

          {/* Correlation & Root Cause Analysis */}
          <Card className="space-y-4 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
              <h2 className="text-base font-semibold text-slate-100">
                Root Cause &amp; Correlation
              </h2>
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                <Badge variant="neutral">{inc.correlation.alert_count} alerts</Badge>
                <Badge variant="neutral">
                  {inc.correlation.unique_fingerprints} fingerprints
                </Badge>
                {inc.correlation.cascading_failure && (
                  <Badge variant="warning">Cascading failure</Badge>
                )}
              </div>
            </div>

            {inc.correlation.cascade_chain.length > 0 && (
              <p className="text-xs text-slate-300">
                Cascade chain:{" "}
                <span className="font-mono text-slate-200">
                  {inc.correlation.cascade_chain.join(" -> ")}
                </span>
              </p>
            )}

            {inc.root_cause ? (
              <HypothesisCard hypothesis={inc.root_cause} heading="Primary Root Cause" />
            ) : (
              <p className="text-sm text-slate-400">
                No primary root-cause hypothesis recorded for this incident yet.
              </p>
            )}

            {inc.alternative_hypotheses.length > 0 && (
              <div className="space-y-2.5">
                <h3 className="text-sm font-medium text-slate-200">
                  Alternative Hypotheses ({inc.alternative_hypotheses.length})
                </h3>
                <div className="space-y-2.5">
                  {inc.alternative_hypotheses.map((hyp, idx) => (
                    <HypothesisCard
                      key={`${hyp.title}-${idx}`}
                      hypothesis={hyp}
                      heading={`Alternative Hypothesis #${idx + 1}`}
                      headingLevel="h4"
                    />
                  ))}
                </div>
              </div>
            )}

            <div className="grid gap-4 border-t border-slate-800/80 pt-3 sm:grid-cols-2">
              <div>
                <p className="text-xs font-medium text-slate-400">Evidence References</p>
                {inc.evidence_refs.length > 0 ? (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {inc.evidence_refs.map((ref) => (
                      <span
                        key={ref}
                        className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-xs text-slate-300"
                      >
                        {ref}
                      </span>
                    ))}
                  </div>
                ) : (
                  <p className="mt-1 text-xs text-slate-500">None referenced</p>
                )}
              </div>

              <div>
                <p className="text-xs font-medium text-slate-400">Related Incidents</p>
                {inc.related_incidents.length > 0 ? (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {inc.related_incidents.map((relId) =>
                      isValidIncidentId(relId) ? (
                        <Link
                          key={relId}
                          to={`/incidents/${encodeURIComponent(relId.trim())}`}
                          state={{ fromSearch }}
                          className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2 py-0.5 font-mono text-xs text-indigo-300 hover:bg-indigo-500/20"
                        >
                          {relId}
                        </Link>
                      ) : (
                        <span
                          key={relId}
                          className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-xs text-slate-400"
                        >
                          {relId}
                        </span>
                      ),
                    )}
                  </div>
                ) : (
                  <p className="mt-1 text-xs text-slate-500">No linked incidents</p>
                )}
              </div>
            </div>
          </Card>

          {/* Advisory Recommendations */}
          {inc.recommendations.length > 0 && (
            <Card className="space-y-3 p-5">
              <div className="border-b border-slate-800/80 pb-3">
                <h2 className="text-base font-semibold text-slate-100">
                  Advisory Remediation Guidance
                </h2>
                <p className="text-xs text-slate-400">
                  Read-only recommendations. Commands are never executed automatically by the control
                  plane.
                </p>
              </div>
              <div className="space-y-3">
                {inc.recommendations.map((rec) => (
                  <div
                    key={rec.action_id}
                    className="space-y-2 rounded-md border border-slate-800 bg-slate-950/60 p-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-medium text-slate-100">{rec.title}</span>
                      <div className="flex items-center gap-1.5">
                        <Badge variant="neutral">{rec.action_type}</Badge>
                        <IncidentRiskBadge risk={rec.risk_level} />
                      </div>
                    </div>
                    <p className="text-slate-300">{rec.description}</p>
                    {rec.command && (
                      <pre className="overflow-x-auto rounded border border-slate-800 bg-slate-900 p-2 font-mono text-xs text-indigo-200">
                        {rec.command}
                      </pre>
                    )}
                    <p className="text-slate-400">
                      <span className="font-medium text-slate-300">Verification:</span>{" "}
                      {rec.verification_step}
                    </p>
                    <p className="text-amber-300/90">{rec.advisory_warning}</p>
                  </div>
                ))}
              </div>
            </Card>
          )}

          {/* Paginated Sanitized Evidence */}
          <IncidentEvidenceSection
            evidence={evidence}
            limit={evidenceLimit}
            offset={evidenceOffset}
            onOffsetChange={onEvidenceOffsetChange}
            onRetry={onRefreshEvidence}
          />

          {/* Timeline & Status History */}
          <div className="grid gap-6 lg:grid-cols-2">
            <Card className="space-y-3 p-5">
              <h2 className="text-base font-semibold text-slate-100">
                Operational Timeline ({inc.timeline.length})
              </h2>
              {inc.timeline.length === 0 ? (
                <p className="text-xs text-slate-400">No timeline events recorded.</p>
              ) : (
                <ol className="space-y-2.5">
                  {inc.timeline.map((entry, idx) => (
                    <li
                      key={`${entry.timestamp}-${idx}`}
                      className="rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <span className="font-mono text-slate-400">
                          {formatTimestampWithDate(entry.timestamp)}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <Badge variant="neutral">{SOURCE_LABELS[entry.source]}</Badge>
                          <IncidentSeverityBadge severity={entry.severity} />
                        </div>
                      </div>
                      <p className="mt-1 font-mono text-[11px] text-slate-400">
                        Component: {entry.component}
                      </p>
                      <p className="mt-1 text-slate-200">{entry.event}</p>
                    </li>
                  ))}
                </ol>
              )}
            </Card>

            <Card className="space-y-3 p-5">
              <h2 className="text-base font-semibold text-slate-100">
                Lifecycle Status History ({inc.status_history.length})
              </h2>
              {inc.status_history.length === 0 ? (
                <p className="text-xs text-slate-400">
                  No API status transitions recorded yet.
                </p>
              ) : (
                <ol className="space-y-2.5">
                  {inc.status_history.map((entry) => (
                    <li
                      key={entry.id}
                      className="rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <span className="font-mono font-medium text-slate-200">
                          {entry.from_status ?? "INIT"} -&gt; {entry.to_status}
                        </span>
                        <span className="font-mono text-slate-400">
                          {formatTimestampWithDate(entry.changed_at)}
                        </span>
                      </div>
                      <p className="mt-1 text-slate-400">
                        Action <span className="font-mono text-slate-300">{entry.action}</span> by{" "}
                        <span className="font-medium text-slate-200">{entry.actor_username}</span>
                      </p>
                      {entry.note && (
                        <p className="mt-1 whitespace-pre-wrap text-slate-300">{entry.note}</p>
                      )}
                    </li>
                  ))}
                </ol>
              )}
            </Card>
          </div>
        </>
      ) : null}
    </div>
  );
}
