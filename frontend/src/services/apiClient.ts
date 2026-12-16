import { ApiClientError, isApiErrorResponse } from "../utils/errors";

const DEFAULT_API_BASE_PATH = "/api/v1";
const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function getApiBasePath(): string {
  const configured = import.meta.env.VITE_API_BASE_PATH;
  if (typeof configured === "string" && configured.trim().length > 0) {
    return configured.trim().replace(/\/+$/, "");
  }
  return DEFAULT_API_BASE_PATH;
}

type CsrfTokenProvider = () => string | null;
type UnauthorizedHandler = () => void;

let csrfTokenProvider: CsrfTokenProvider = () => null;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function configureApiClientAuth(options: {
  getCsrfToken: CsrfTokenProvider;
  onUnauthorized: UnauthorizedHandler;
}): void {
  csrfTokenProvider = options.getCsrfToken;
  unauthorizedHandler = options.onUnauthorized;
}

export interface ApiRequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** Skip triggering the global unauthorized handler (used for /auth/login and /auth/me bootstrap). */
  skipUnauthorizedCallback?: boolean;
  /** Skip attaching X-CSRF-Token (only valid for unauthenticated POST /auth/login). */
  skipCsrfHeader?: boolean;
}

function normalizeEndpointPath(path: string): string {
  const base = getApiBasePath();
  const suffix = path.startsWith("/") ? path : `/${path}`;
  return `${base}${suffix}`;
}

function parseRetryAfter(headerValue: string | null): number | null {
  if (!headerValue) {
    return null;
  }
  const parsed = Number.parseInt(headerValue, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");

  let requestBody: BodyInit | undefined;
  if (typeof FormData !== "undefined" && options.body instanceof FormData) {
    requestBody = options.body;
  } else if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    requestBody = JSON.stringify(options.body);
  }

  if (UNSAFE_METHODS.has(method) && !options.skipCsrfHeader) {
    const csrfToken = csrfTokenProvider();
    if (csrfToken) {
      headers.set("X-CSRF-Token", csrfToken);
    }
  }

  let response: Response;
  try {
    response = await fetch(normalizeEndpointPath(path), {
      method,
      credentials: "include",
      headers,
      body: requestBody,
      signal: options.signal,
    });
  } catch (networkErr) {
    if (networkErr instanceof DOMException && networkErr.name === "AbortError") {
      throw networkErr;
    }
    throw new ApiClientError({
      status: 0,
      code: "NETWORK_ERROR",
      message: "Unable to reach the DevOps AI API server. Check that the backend is running.",
    });
  }

  const headerRequestId = response.headers.get("X-Request-ID");
  const retryAfter = parseRetryAfter(response.headers.get("Retry-After"));
  const rawText = await response.text();
  let parsedJson: unknown = null;

  if (rawText.trim().length > 0) {
    try {
      parsedJson = JSON.parse(rawText) as unknown;
    } catch {
      parsedJson = null;
    }
  }

  if (!response.ok) {
    if (response.status === 401 && !options.skipUnauthorizedCallback && unauthorizedHandler) {
      unauthorizedHandler();
    }

    if (isApiErrorResponse(parsedJson)) {
      throw new ApiClientError({
        status: response.status,
        code: parsedJson.error.code,
        message: parsedJson.error.message,
        requestId: parsedJson.error.request_id,
        retryAfterSeconds: retryAfter,
      });
    }

    const fallbackMsg =
      response.status >= 500
        ? `Backend service error (HTTP ${response.status}). Verify the FastAPI server is healthy.`
        : `Request failed with HTTP ${response.status}.`;
    throw new ApiClientError({
      status: response.status,
      code: `HTTP_${response.status}`,
      message: fallbackMsg,
      requestId: headerRequestId,
      retryAfterSeconds: retryAfter,
    });
  }

  if (parsedJson === null) {
    throw new ApiClientError({
      status: response.status,
      code: "INVALID_RESPONSE",
      message: "Received an empty or non-JSON response from the API server.",
      requestId: headerRequestId,
    });
  }

  return parsedJson as T;
}
