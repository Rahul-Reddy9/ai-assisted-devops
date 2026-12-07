import { CheckCircle2, Lock, ShieldCheck } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import type { FormattedSliceError } from "../../hooks/asyncSlice";
import type { IncidentMutationAction } from "../../hooks/useIncidentDetail";
import {
  ALLOWED_INCIDENT_TRANSITIONS,
  MAX_NOTE_LENGTH,
  MAX_RESOLUTION_SUMMARY_LENGTH,
} from "../../services/incidentsApi";
import type { IncidentDetailResponse, IncidentStatus, UserProfile } from "../../types/api";
import { formatTimestampWithDate } from "../../utils/formatters";
import { hasPermission } from "../../utils/permissions";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { ErrorAlert } from "../ui/ErrorAlert";
import { formatIncidentStatusLabel } from "./incidentLabels";

interface IncidentLifecycleActionsProps {
  incident: IncidentDetailResponse;
  user: UserProfile | null;
  activeAction: IncidentMutationAction | null;
  actionNotice: string | null;
  actionError: FormattedSliceError | null;
  onAcknowledge: (note?: string) => Promise<boolean>;
  onUpdateStatus: (status: IncidentStatus, note?: string) => Promise<boolean>;
  onResolve: (resolutionSummary?: string) => Promise<boolean>;
}

export function IncidentLifecycleActions({
  incident,
  user,
  activeAction,
  actionNotice,
  actionError,
  onAcknowledge,
  onUpdateStatus,
  onResolve,
}: IncidentLifecycleActionsProps) {
  const canWrite = hasPermission(user, "incidents:write");
  const allowedTargets = ALLOWED_INCIDENT_TRANSITIONS[incident.status];
  const firstAllowedTarget = allowedTargets[0] ?? "";

  const [ackNote, setAckNote] = useState("");
  const [targetStatus, setTargetStatus] = useState<IncidentStatus | "">(firstAllowedTarget);
  const [transitionNote, setTransitionNote] = useState("");
  const [resolutionSummary, setResolutionSummary] = useState("");

  useEffect(() => {
    const nextTargets = ALLOWED_INCIDENT_TRANSITIONS[incident.status];
    setTargetStatus(nextTargets[0] ?? "");
  }, [incident.incident_id, incident.status]);

  useEffect(() => {
    setAckNote("");
    setTransitionNote("");
    setResolutionSummary("");
  }, [incident.incident_id]);

  if (!canWrite) {
    return (
      <Card className="space-y-2 p-5">
        <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">
          <ShieldCheck className="h-4 w-4 text-slate-400" aria-hidden="true" />
          <h2>Lifecycle Actions</h2>
        </div>
        <p className="text-xs text-slate-400">
          Read-only viewer access: acknowledging, transitioning, or resolving incidents requires{" "}
          <span className="font-mono text-slate-300">incidents:write</span> permissions
          (Operator or Admin role).
        </p>
      </Card>
    );
  }

  const isMutating = activeAction !== null;
  const isClosed = incident.status === "CLOSED";
  const isResolved = incident.status === "RESOLVED";
  const isAlreadyAcked = Boolean(incident.acknowledged_at);

  const handleAcknowledge = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const ok = await onAcknowledge(ackNote);
    if (ok) {
      setAckNote("");
    }
  };

  const handleTransition = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!targetStatus) {
      return;
    }
    const ok = await onUpdateStatus(targetStatus, transitionNote);
    if (ok) {
      setTransitionNote("");
    }
  };

  const handleResolve = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const ok = await onResolve(resolutionSummary);
    if (ok) {
      setResolutionSummary("");
    }
  };

  return (
    <Card className="space-y-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Lifecycle Actions</h2>
          <p className="text-xs text-slate-400">
            Optimistically versioned transitions (expected version{" "}
            <span className="font-mono text-slate-300">v{incident.version}</span>).
          </p>
        </div>
      </div>

      {actionNotice && (
        <div
          role="status"
          className="rounded-md border border-emerald-500/40 bg-emerald-950/30 p-3 text-xs text-emerald-100"
        >
          {actionNotice}
        </div>
      )}

      {actionError && (
        <ErrorAlert
          title={actionError.title}
          message={actionError.message}
          code={actionError.code}
          requestId={actionError.requestId}
        />
      )}

      {isClosed ? (
        <div className="flex items-start gap-2.5 rounded-md border border-slate-800 bg-slate-950/70 p-3.5 text-xs text-slate-300">
          <Lock className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" aria-hidden="true" />
          <div>
            <p className="font-medium text-slate-200">Terminal CLOSED State</p>
            <p className="mt-0.5 text-slate-400">
              This incident is closed and immutable. No further acknowledgements, status updates,
              or resolutions are permitted.
            </p>
          </div>
        </div>
      ) : (
        <div className="grid gap-4 lg:grid-cols-3">
          {/* Acknowledge */}
          <form
            onSubmit={handleAcknowledge}
            className="flex flex-col justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 p-3.5"
          >
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-100">Acknowledge Incident</h3>
              {isResolved ? (
                <p className="text-xs text-slate-400">
                  Resolved incidents cannot be acknowledged unless reopened to Investigating.
                </p>
              ) : isAlreadyAcked ? (
                <p className="flex items-center gap-1.5 text-xs text-emerald-300">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span>
                    Acknowledged by {incident.acknowledged_by ?? "operator"} at{" "}
                    {formatTimestampWithDate(incident.acknowledged_at)}
                  </span>
                </p>
              ) : (
                <div className="space-y-1.5">
                  <label htmlFor="incident-ack-note" className="block text-xs text-slate-300">
                    Note (optional)
                  </label>
                  <input
                    id="incident-ack-note"
                    type="text"
                    maxLength={MAX_NOTE_LENGTH}
                    value={ackNote}
                    onChange={(e) => setAckNote(e.target.value)}
                    disabled={isMutating}
                    placeholder="On-call reviewing pod logs..."
                    className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 disabled:opacity-60"
                  />
                </div>
              )}
            </div>
            <div>
              <Button
                type="submit"
                variant="secondary"
                isLoading={activeAction === "acknowledge"}
                disabled={isMutating || isResolved || isAlreadyAcked}
                className="w-full"
              >
                {activeAction === "acknowledge" ? "Acknowledging..." : "Acknowledge"}
              </Button>
            </div>
          </form>

          {/* Status transition (PATCH) */}
          <form
            onSubmit={handleTransition}
            className="flex flex-col justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 p-3.5"
          >
            <div className="space-y-2.5">
              <h3 className="text-sm font-medium text-slate-100">Update Status</h3>
              <div className="space-y-1.5">
                <label htmlFor="incident-target-status" className="block text-xs text-slate-300">
                  Target status
                </label>
                <select
                  id="incident-target-status"
                  value={targetStatus}
                  onChange={(e) => setTargetStatus(e.target.value as IncidentStatus)}
                  disabled={isMutating || allowedTargets.length === 0}
                  className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500 disabled:opacity-60"
                >
                  {allowedTargets.map((status) => (
                    <option key={status} value={status}>
                      {formatIncidentStatusLabel(status)} ({status})
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-1.5">
                <label htmlFor="incident-transition-note" className="block text-xs text-slate-300">
                  Transition note (optional)
                </label>
                <input
                  id="incident-transition-note"
                  type="text"
                  maxLength={MAX_NOTE_LENGTH}
                  value={transitionNote}
                  onChange={(e) => setTransitionNote(e.target.value)}
                  disabled={isMutating}
                  placeholder="Escalated / isolated component..."
                  className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 disabled:opacity-60"
                />
              </div>
            </div>
            <div>
              <Button
                type="submit"
                variant="secondary"
                isLoading={activeAction === "updateStatus"}
                disabled={isMutating || !targetStatus}
                className="w-full"
              >
                {activeAction === "updateStatus" ? "Updating..." : "Update status"}
              </Button>
            </div>
          </form>

          {/* Resolve */}
          <form
            onSubmit={handleResolve}
            className="flex flex-col justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 p-3.5"
          >
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-100">Resolve Incident</h3>
              {isResolved ? (
                <p className="flex items-center gap-1.5 text-xs text-emerald-300">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span>
                    Resolved by {incident.resolved_by ?? "operator"} at{" "}
                    {formatTimestampWithDate(incident.resolved_at)}. Reopen to Investigating to
                    resume active response, or transition to Closed.
                  </span>
                </p>
              ) : (
                <div className="space-y-1.5">
                  <label htmlFor="incident-resolve-summary" className="block text-xs text-slate-300">
                    Resolution summary (optional)
                  </label>
                  <textarea
                    id="incident-resolve-summary"
                    rows={2}
                    maxLength={MAX_RESOLUTION_SUMMARY_LENGTH}
                    value={resolutionSummary}
                    onChange={(e) => setResolutionSummary(e.target.value)}
                    disabled={isMutating}
                    placeholder="Mitigation applied and recovery verified..."
                    className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 disabled:opacity-60"
                  />
                </div>
              )}
            </div>
            <div>
              <Button
                type="submit"
                variant="primary"
                isLoading={activeAction === "resolve"}
                disabled={isMutating || isResolved}
                className="w-full"
              >
                {activeAction === "resolve" ? "Resolving..." : "Resolve incident"}
              </Button>
            </div>
          </form>
        </div>
      )}
    </Card>
  );
}
