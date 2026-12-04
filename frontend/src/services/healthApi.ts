import type { HealthDetailsResponse, PublicHealthResponse } from "../types/api";
import { ApiClientError } from "../utils/errors";
import { apiRequest } from "./apiClient";

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function validateHealthDetails(raw: unknown): HealthDetailsResponse {
  if (!isPlainRecord(raw)) {
    throw new ApiClientError({
      status: 500,
      code: "INVALID_RESPONSE",
      message: "Malformed health details payload from API server.",
    });
  }
  const caps = raw.capabilities;
  if (
    !isPlainRecord(raw.liveness) ||
    typeof raw.readiness_status_code !== "number" ||
    !isPlainRecord(raw.readiness) ||
    !isPlainRecord(caps) ||
    typeof caps.gemini_configured !== "boolean" ||
    typeof caps.github_configured !== "boolean" ||
    typeof caps.prometheus_configured !== "boolean"
  ) {
    throw new ApiClientError({
      status: 500,
      code: "INVALID_RESPONSE",
      message: "Health details response is missing required fields.",
    });
  }
  return raw as unknown as HealthDetailsResponse;
}

export function fetchPublicHealth(signal?: AbortSignal): Promise<PublicHealthResponse> {
  return apiRequest<PublicHealthResponse>("/health", {
    method: "GET",
    signal,
    skipUnauthorizedCallback: true,
  });
}

export async function fetchHealthDetails(signal?: AbortSignal): Promise<HealthDetailsResponse> {
  const payload = await apiRequest<unknown>("/health/details", {
    method: "GET",
    signal,
  });
  return validateHealthDetails(payload);
}
