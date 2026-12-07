import { useLocation, useParams } from "react-router-dom";
import { IncidentDetailView } from "../components/incidents/IncidentDetailView";
import { useAuth } from "../hooks/useAuth";
import { useIncidentDetail } from "../hooks/useIncidentDetail";

interface IncidentLocationState {
  fromSearch?: string;
}

export function IncidentDetailPage() {
  const { incidentId } = useParams<{ incidentId: string }>();
  const location = useLocation();
  const { session } = useAuth();
  const user = session?.user ?? null;

  const locState = location.state as IncidentLocationState | null;
  const fromSearch =
    locState && typeof locState.fromSearch === "string" && locState.fromSearch.startsWith("?")
      ? locState.fromSearch
      : "";
  const backTo = `/incidents${fromSearch}`;

  const {
    detail,
    evidence,
    evidenceLimit,
    evidenceOffset,
    setEvidenceOffset,
    refreshDetail,
    refreshEvidence,
    activeAction,
    actionNotice,
    actionError,
    acknowledge,
    changeStatus,
    resolve,
  } = useIncidentDetail(incidentId);

  return (
    <IncidentDetailView
      incidentId={incidentId}
      fromSearch={fromSearch}
      backTo={backTo}
      user={user}
      detail={detail}
      evidence={evidence}
      evidenceLimit={evidenceLimit}
      evidenceOffset={evidenceOffset}
      onEvidenceOffsetChange={setEvidenceOffset}
      onRefreshDetail={() => void refreshDetail()}
      onRefreshEvidence={() => void refreshEvidence()}
      activeAction={activeAction}
      actionNotice={actionNotice}
      actionError={actionError}
      onAcknowledge={acknowledge}
      onUpdateStatus={changeStatus}
      onResolve={resolve}
    />
  );
}
