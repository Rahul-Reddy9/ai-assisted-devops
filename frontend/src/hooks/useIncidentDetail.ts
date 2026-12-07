import { useCallback, useEffect, useRef, useState } from "react";
import {
  acknowledgeIncident,
  DEFAULT_EVIDENCE_LIMIT,
  fetchIncidentDetail,
  fetchIncidentEvidence,
  MAX_PAGINATION_OFFSET,
  resolveIncident,
  updateIncidentStatus,
} from "../services/incidentsApi";
import type {
  IncidentDetailResponse,
  IncidentEvidenceResponse,
  IncidentStatus,
} from "../types/api";
import { ApiClientError, formatApiErrorMessage } from "../utils/errors";
import {
  isAbortError,
  runAsyncSlice,
  type FormattedSliceError,
  type SliceState,
} from "./asyncSlice";

export type IncidentMutationAction = "acknowledge" | "updateStatus" | "resolve";

export function useIncidentDetail(incidentId: string | undefined) {
  const [detail, setDetail] = useState<SliceState<IncidentDetailResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [evidence, setEvidence] = useState<SliceState<IncidentEvidenceResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [evidenceOffset, setEvidenceOffsetState] = useState(0);
  const [evidenceLimit] = useState(DEFAULT_EVIDENCE_LIMIT);

  const [activeAction, setActiveAction] = useState<IncidentMutationAction | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<FormattedSliceError | null>(null);

  const mountedRef = useRef(true);
  const detailControllerRef = useRef<AbortController | null>(null);
  const evidenceControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);

  const detailSeqRef = useRef(0);
  const evidenceSeqRef = useRef(0);
  const mutationSeqRef = useRef(0);
  const activeActionRef = useRef<IncidentMutationAction | null>(null);
  const detailDataRef = useRef<IncidentDetailResponse | null>(null);
  detailDataRef.current = detail.data;

  const loadDetail = useCallback(async (targetId: string): Promise<boolean> => {
    return runAsyncSlice({
      mountedRef,
      controllerRef: detailControllerRef,
      seqRef: detailSeqRef,
      setState: setDetail,
      fetcher: (signal) => fetchIncidentDetail(targetId, { signal }),
    });
  }, []);

  const loadEvidence = useCallback(
    async (targetId: string, offset: number): Promise<boolean> => {
      return runAsyncSlice({
        mountedRef,
        controllerRef: evidenceControllerRef,
        seqRef: evidenceSeqRef,
        setState: setEvidence,
        fetcher: (signal) =>
          fetchIncidentEvidence(targetId, {
            limit: evidenceLimit,
            offset,
            signal,
          }),
      });
    },
    [evidenceLimit],
  );

  const abortAll = useCallback(() => {
    mountedRef.current = false;
    detailSeqRef.current += 1;
    evidenceSeqRef.current += 1;
    mutationSeqRef.current += 1;
    detailControllerRef.current?.abort();
    evidenceControllerRef.current?.abort();
    mutationControllerRef.current?.abort();
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    mutationSeqRef.current += 1;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
    activeActionRef.current = null;
    setActiveAction(null);
    setActionNotice(null);
    setActionError(null);
    setEvidenceOffsetState(0);

    if (!incidentId) {
      detailSeqRef.current += 1;
      evidenceSeqRef.current += 1;
      detailControllerRef.current?.abort();
      evidenceControllerRef.current?.abort();
      setDetail({
        data: null,
        loading: false,
        error: {
          title: "Invalid incident route",
          message: "Missing incident identifier.",
          code: "VALIDATION_ERROR",
          requestId: null,
        },
      });
      setEvidence({ data: null, loading: false, error: null });
      return () => {
        abortAll();
      };
    }

    setDetail({ data: null, loading: true, error: null });
    setEvidence({ data: null, loading: true, error: null });
    void loadDetail(incidentId);
    void loadEvidence(incidentId, 0);

    return () => {
      abortAll();
    };
  }, [abortAll, incidentId, loadDetail, loadEvidence]);

  const setEvidenceOffset = useCallback(
    (nextOffset: number) => {
      if (!incidentId) {
        return;
      }
      const normalized = Number.isFinite(nextOffset) ? Math.trunc(nextOffset) : 0;
      const clamped = Math.max(0, Math.min(MAX_PAGINATION_OFFSET, normalized));
      setEvidenceOffsetState(clamped);
      void loadEvidence(incidentId, clamped);
    },
    [incidentId, loadEvidence],
  );

  const refreshDetail = useCallback(() => {
    if (!incidentId) {
      return Promise.resolve(false);
    }
    return loadDetail(incidentId);
  }, [incidentId, loadDetail]);

  const refreshEvidence = useCallback(() => {
    if (!incidentId) {
      return Promise.resolve(false);
    }
    return loadEvidence(incidentId, evidenceOffset);
  }, [evidenceOffset, incidentId, loadEvidence]);

  const runMutation = useCallback(
    async (
      action: IncidentMutationAction,
      executor: (signal: AbortSignal, current: IncidentDetailResponse) => Promise<IncidentDetailResponse>,
      buildSuccessNotice: (updated: IncidentDetailResponse) => string,
    ): Promise<boolean> => {
      const current = detailDataRef.current;
      if (!incidentId || !current || activeActionRef.current !== null) {
        return false;
      }

      // Cancel any in-flight detail GET and reset any pending refresh loading state so
      // an aborted GET can neither overwrite later state nor leave detail.loading stuck true.
      detailControllerRef.current?.abort();
      detailControllerRef.current = null;
      detailSeqRef.current += 1;
      setDetail((prev) => (prev.loading ? { ...prev, loading: false } : prev));

      const controller = new AbortController();
      const seq = ++mutationSeqRef.current;
      mutationControllerRef.current = controller;
      activeActionRef.current = action;
      setActiveAction(action);
      setActionNotice(null);
      setActionError(null);

      try {
        const updated = await executor(controller.signal, current);
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== mutationSeqRef.current
        ) {
          return false;
        }
        detailSeqRef.current += 1;
        setDetail({ data: updated, loading: false, error: null });
        setActionNotice(buildSuccessNotice(updated));
        return true;
      } catch (err) {
        if (
          isAbortError(err) ||
          controller.signal.aborted ||
          !mountedRef.current ||
          seq !== mutationSeqRef.current
        ) {
          return false;
        }
        setActionError(formatApiErrorMessage(err));
        if (err instanceof ApiClientError && err.status === 409) {
          await loadDetail(incidentId);
        }
        return false;
      } finally {
        if (mutationControllerRef.current === controller) {
          mutationControllerRef.current = null;
        }
        if (seq === mutationSeqRef.current) {
          activeActionRef.current = null;
          if (mountedRef.current) {
            setActiveAction(null);
          }
        }
      }
    },
    [incidentId, loadDetail],
  );

  const acknowledge = useCallback(
    (note?: string) =>
      runMutation(
        "acknowledge",
        (signal, current) =>
          acknowledgeIncident(
            current.incident_id,
            { note: note ?? null, expected_version: current.version },
            { signal },
          ),
        (updated) =>
          `Incident ${updated.incident_id} acknowledged${
            updated.acknowledged_by ? ` by ${updated.acknowledged_by}` : ""
          } (v${updated.version}).`,
      ),
    [runMutation],
  );

  const changeStatus = useCallback(
    (status: IncidentStatus, note?: string) =>
      runMutation(
        "updateStatus",
        (signal, current) =>
          updateIncidentStatus(
            current.incident_id,
            { status, note: note ?? null, expected_version: current.version },
            { signal },
          ),
        (updated) =>
          `Incident ${updated.incident_id} transitioned to ${updated.status} (v${updated.version}).`,
      ),
    [runMutation],
  );

  const resolve = useCallback(
    (resolutionSummary?: string) =>
      runMutation(
        "resolve",
        (signal, current) =>
          resolveIncident(
            current.incident_id,
            {
              resolution_summary: resolutionSummary ?? null,
              expected_version: current.version,
            },
            { signal },
          ),
        (updated) =>
          `Incident ${updated.incident_id} resolved${
            updated.resolved_by ? ` by ${updated.resolved_by}` : ""
          } (v${updated.version}).`,
      ),
    [runMutation],
  );

  return {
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
  };
}
