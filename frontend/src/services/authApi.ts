import type { AuthMeResponse, LoginRequest, LoginResponse, LogoutResponse } from "../types/api";
import { apiRequest } from "./apiClient";

export function loginWithCredentials(payload: LoginRequest): Promise<LoginResponse> {
  return apiRequest<LoginResponse>("/auth/login", {
    method: "POST",
    body: payload,
    skipCsrfHeader: true,
    skipUnauthorizedCallback: true,
  });
}

export function fetchCurrentSession(signal?: AbortSignal): Promise<AuthMeResponse> {
  return apiRequest<AuthMeResponse>("/auth/me", {
    method: "GET",
    signal,
    skipUnauthorizedCallback: true,
  });
}

export function logoutCurrentSession(): Promise<LogoutResponse> {
  return apiRequest<LogoutResponse>("/auth/logout", {
    method: "POST",
    skipUnauthorizedCallback: true,
  });
}
