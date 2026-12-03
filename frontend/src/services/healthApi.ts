import type { HealthDetailsResponse, PublicHealthResponse } from "../types/api";
import { apiRequest } from "./apiClient";

export function fetchPublicHealth(signal?: AbortSignal): Promise<PublicHealthResponse> {
  return apiRequest<PublicHealthResponse>("/health", {
    method: "GET",
    signal,
    skipUnauthorizedCallback: true,
  });
}

export function fetchHealthDetails(signal?: AbortSignal): Promise<HealthDetailsResponse> {
  return apiRequest<HealthDetailsResponse>("/health/details", {
    method: "GET",
    signal,
  });
}
