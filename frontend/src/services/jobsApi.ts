import type { JobListResponse, JobResponse, JobStatus } from "../types/api";
import { ApiClientError } from "../utils/errors";
import { apiRequest } from "./apiClient";

export const JOB_STATUSES: readonly JobStatus[] = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "cancelled",
] as const;

export const DEFAULT_JOBS_LIMIT = 20;
export const MAX_JOBS_LIMIT = 200;

const JOB_STATUS_SET = new Set<string>(JOB_STATUSES);

export function isValidJobStatus(value: string): value is JobStatus {
  return JOB_STATUS_SET.has(value);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || value === undefined || typeof value === "string";
}

function malformedJobsError(message: string): ApiClientError {
  return new ApiClientError({
    status: 500,
    code: "INVALID_RESPONSE",
    message,
  });
}

function validateJobResponse(raw: unknown): JobResponse {
  if (!isPlainRecord(raw)) {
    throw malformedJobsError("Malformed job record payload from API server.");
  }
  if (
    typeof raw.id !== "string" ||
    raw.id.trim().length === 0 ||
    typeof raw.job_type !== "string" ||
    typeof raw.status !== "string" ||
    !JOB_STATUS_SET.has(raw.status) ||
    typeof raw.cancel_requested !== "boolean" ||
    typeof raw.timeout_seconds !== "number" ||
    !Number.isFinite(raw.timeout_seconds) ||
    !isNullableString(raw.queue_deadline_at) ||
    !isNullableString(raw.deadline_at) ||
    typeof raw.created_by !== "string" ||
    !isPlainRecord(raw.payload) ||
    !isNullableString(raw.error_message) ||
    typeof raw.progress !== "number" ||
    !Number.isFinite(raw.progress) ||
    typeof raw.created_at !== "string" ||
    !isNullableString(raw.started_at) ||
    !isNullableString(raw.finished_at)
  ) {
    throw malformedJobsError("Job record response is missing required fields.");
  }

  return raw as unknown as JobResponse;
}

function validateJobListResponse(raw: unknown): JobListResponse {
  if (!isPlainRecord(raw)) {
    throw malformedJobsError("Malformed jobs list payload from API server.");
  }
  if (
    !Array.isArray(raw.items) ||
    typeof raw.total !== "number" ||
    !Number.isFinite(raw.total) ||
    typeof raw.limit !== "number" ||
    !Number.isFinite(raw.limit) ||
    typeof raw.offset !== "number" ||
    !Number.isFinite(raw.offset)
  ) {
    throw malformedJobsError("Jobs list response is missing required pagination fields.");
  }

  for (const item of raw.items) {
    validateJobResponse(item);
  }

  return raw as unknown as JobListResponse;
}

function validateJobId(jobId: string): string {
  const trimmed = typeof jobId === "string" ? jobId.trim() : "";
  if (!trimmed) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: "Job identifier must be non-empty.",
    });
  }
  return trimmed;
}

export async function fetchJobs(options?: {
  status?: JobStatus | "" | string;
  limit?: number;
  offset?: number;
  signal?: AbortSignal;
}): Promise<JobListResponse> {
  const params = new URLSearchParams();

  if (options?.status && options.status.length > 0) {
    if (!isValidJobStatus(options.status)) {
      throw new ApiClientError({
        status: 422,
        code: "VALIDATION_ERROR",
        message: `Unsupported job status '${options.status}'. Allowed: ${JOB_STATUSES.join(", ")}.`,
      });
    }
    params.set("status", options.status);
  }

  const limit = options?.limit ?? DEFAULT_JOBS_LIMIT;
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_JOBS_LIMIT) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Invalid jobs limit '${limit}'. Must be an integer between 1 and ${MAX_JOBS_LIMIT}.`,
    });
  }
  params.set("limit", String(limit));

  const offset = options?.offset ?? 0;
  if (!Number.isInteger(offset) || offset < 0) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Invalid jobs offset '${offset}'. Must be a non-negative integer.`,
    });
  }
  params.set("offset", String(offset));

  const payload = await apiRequest<unknown>(`/jobs?${params.toString()}`, {
    method: "GET",
    signal: options?.signal,
  });
  return validateJobListResponse(payload);
}

export async function fetchJobById(
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<JobResponse> {
  const cleanId = validateJobId(jobId);
  const payload = await apiRequest<unknown>(`/jobs/${encodeURIComponent(cleanId)}`, {
    method: "GET",
    signal: options?.signal,
  });
  return validateJobResponse(payload);
}

export async function cancelJob(
  jobId: string,
  options?: { signal?: AbortSignal },
): Promise<JobResponse> {
  const cleanId = validateJobId(jobId);
  const payload = await apiRequest<unknown>(`/jobs/${encodeURIComponent(cleanId)}/cancel`, {
    method: "POST",
    signal: options?.signal,
  });
  return validateJobResponse(payload);
}
