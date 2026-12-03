import type { ErrorResponse } from "../types/api";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly retryAfterSeconds: number | null;

  constructor(options: {
    status: number;
    code: string;
    message: string;
    requestId?: string | null;
    retryAfterSeconds?: number | null;
  }) {
    super(options.message);
    this.name = "ApiClientError";
    this.status = options.status;
    this.code = options.code;
    this.requestId = options.requestId ?? null;
    this.retryAfterSeconds = options.retryAfterSeconds ?? null;
  }
}

export function isApiErrorResponse(value: unknown): value is ErrorResponse {
  if (!value || typeof value !== "object") {
    return false;
  }
  const errorObj = (value as { error?: unknown }).error;
  if (!errorObj || typeof errorObj !== "object") {
    return false;
  }
  const candidate = errorObj as Record<string, unknown>;
  return (
    typeof candidate.code === "string" &&
    typeof candidate.message === "string" &&
    typeof candidate.request_id === "string"
  );
}

export function formatApiErrorMessage(err: unknown): {
  title: string;
  message: string;
  code: string | null;
  requestId: string | null;
} {
  if (err instanceof ApiClientError) {
    if (err.code === "RATE_LIMIT_EXCEEDED" && err.retryAfterSeconds) {
      return {
        title: "Too many login attempts",
        message: `${err.message} Retry in ${err.retryAfterSeconds}s.`,
        code: err.code,
        requestId: err.requestId,
      };
    }
    return {
      title: err.status === 401 || err.status === 403 ? "Access denied" : "Request failed",
      message: err.message,
      code: err.code,
      requestId: err.requestId,
    };
  }
  if (err instanceof Error) {
    return {
      title: "Connection error",
      message: err.message,
      code: null,
      requestId: null,
    };
  }
  return {
    title: "Unexpected error",
    message: "An unexpected error occurred.",
    code: null,
    requestId: null,
  };
}
