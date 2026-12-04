import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelJob,
  DEFAULT_JOBS_LIMIT,
  fetchJobById,
  fetchJobs,
} from "../services/jobsApi";
import type { JobListResponse, JobResponse, JobStatus } from "../types/api";
import { ApiClientError, formatApiErrorMessage } from "../utils/errors";
import {
  isAbortError,
  runAsyncSlice,
  type FormattedSliceError,
  type SliceState,
} from "./asyncSlice";

export type JobFilterStatus = JobStatus | "";

export function useJobsData(options?: { limit?: number }) {
  const limit = options?.limit ?? DEFAULT_JOBS_LIMIT;

  const [statusFilter, setStatusFilterState] = useState<JobFilterStatus>("");
  const [offset, setOffsetState] = useState(0);
  const [jobs, setJobs] = useState<SliceState<JobListResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [detail, setDetail] = useState<SliceState<JobResponse>>({
    data: null,
    loading: false,
    error: null,
  });
  const [cancellingJobId, setCancellingJobId] = useState<string | null>(null);
  const [cancelNotice, setCancelNotice] = useState<string | null>(null);
  const [cancelError, setCancelError] = useState<FormattedSliceError | null>(null);

  const mountedRef = useRef(true);
  const statusFilterRef = useRef<JobFilterStatus>(statusFilter);
  const offsetRef = useRef(offset);
  const selectedJobIdRef = useRef<string | null>(selectedJobId);
  const cancellingRef = useRef<string | null>(null);

  const listControllerRef = useRef<AbortController | null>(null);
  const detailControllerRef = useRef<AbortController | null>(null);
  const cancelControllersRef = useRef<Map<string, AbortController>>(new Map());

  const listSeqRef = useRef(0);
  const detailSeqRef = useRef(0);

  const loadJobs = useCallback(
    async (
      targetStatus: JobFilterStatus = statusFilterRef.current,
      targetOffset: number = offsetRef.current,
    ): Promise<boolean> => {
      return runAsyncSlice({
        mountedRef,
        controllerRef: listControllerRef,
        seqRef: listSeqRef,
        setState: setJobs,
        fetcher: (signal) =>
          fetchJobs({
            status: targetStatus,
            limit,
            offset: targetOffset,
            signal,
          }),
      });
    },
    [limit],
  );

  const loadJobDetail = useCallback(async (jobId: string): Promise<boolean> => {
    return runAsyncSlice({
      mountedRef,
      controllerRef: detailControllerRef,
      seqRef: detailSeqRef,
      setState: setDetail,
      fetcher: (signal) => fetchJobById(jobId, { signal }),
    });
  }, []);

  const setStatusFilter = useCallback(
    (nextStatus: JobFilterStatus, onSuccess?: () => void) => {
      statusFilterRef.current = nextStatus;
      offsetRef.current = 0;
      setStatusFilterState(nextStatus);
      setOffsetState(0);
      setCancelNotice(null);
      setCancelError(null);
      void loadJobs(nextStatus, 0).then((ok) => {
        if (mountedRef.current && ok && onSuccess) {
          onSuccess();
        }
      });
    },
    [loadJobs],
  );

  const setOffset = useCallback(
    (nextOffset: number, onSuccess?: () => void) => {
      const clamped = Math.max(0, nextOffset);
      offsetRef.current = clamped;
      setOffsetState(clamped);
      void loadJobs(statusFilterRef.current, clamped).then((ok) => {
        if (mountedRef.current && ok && onSuccess) {
          onSuccess();
        }
      });
    },
    [loadJobs],
  );

  const selectJob = useCallback(
    (jobId: string) => {
      selectedJobIdRef.current = jobId;
      setSelectedJobId(jobId);
      void loadJobDetail(jobId);
    },
    [loadJobDetail],
  );

  const clearSelectedJob = useCallback(() => {
    detailControllerRef.current?.abort();
    detailSeqRef.current += 1;
    selectedJobIdRef.current = null;
    setSelectedJobId(null);
    setDetail({ data: null, loading: false, error: null });
  }, []);

  const cancelJobById = useCallback(
    async (jobId: string): Promise<boolean> => {
      if (cancelControllersRef.current.has(jobId)) {
        return false;
      }
      const controller = new AbortController();
      cancelControllersRef.current.set(jobId, controller);
      cancellingRef.current = jobId;

      setCancellingJobId(jobId);
      setCancelNotice(null);
      setCancelError(null);

      try {
        const updated = await cancelJob(jobId, { signal: controller.signal });
        if (!mountedRef.current || controller.signal.aborted) {
          return false;
        }
        setJobs((prev) => {
          if (!prev.data) {
            return prev;
          }
          return {
            ...prev,
            data: {
              ...prev.data,
              items: prev.data.items.map((item) => (item.id === updated.id ? updated : item)),
            },
          };
        });
        setDetail((prev) =>
          prev.data && prev.data.id === updated.id
            ? { ...prev, data: updated, error: null }
            : prev,
        );
        setCancelNotice(
          updated.status === "cancelled"
            ? `Job ${updated.job_type} (${updated.id}) was cancelled.`
            : `Cancellation requested for running job ${updated.job_type} (${updated.id}).`,
        );
        return true;
      } catch (err) {
        if (isAbortError(err) || controller.signal.aborted || !mountedRef.current) {
          return false;
        }
        setCancelError(formatApiErrorMessage(err));
        if (err instanceof ApiClientError && err.status === 409) {
          void loadJobs(statusFilterRef.current, offsetRef.current);
          if (selectedJobIdRef.current === jobId) {
            void loadJobDetail(jobId);
          }
        }
        return false;
      } finally {
        cancelControllersRef.current.delete(jobId);
        if (cancellingRef.current === jobId) {
          cancellingRef.current = null;
          if (mountedRef.current) {
            setCancellingJobId(null);
          }
        }
      }
    },
    [loadJobDetail, loadJobs],
  );

  const abortAll = useCallback(() => {
    mountedRef.current = false;
    listControllerRef.current?.abort();
    detailControllerRef.current?.abort();
    for (const controller of cancelControllersRef.current.values()) {
      controller.abort();
    }
    cancelControllersRef.current.clear();
  }, []);

  const resetMount = useCallback(() => {
    mountedRef.current = true;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      abortAll();
    };
  }, [abortAll]);

  return {
    jobs,
    statusFilter,
    limit,
    offset,
    setStatusFilter,
    setOffset,
    selectedJobId,
    detail,
    selectJob,
    clearSelectedJob,
    cancellingJobId,
    cancelNotice,
    cancelError,
    cancelJobById,
    loadJobs,
    loadJobDetail,
    abortAll,
    resetMount,
  };
}
