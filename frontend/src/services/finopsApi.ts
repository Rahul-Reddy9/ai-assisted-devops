import type {
  AnomalySeverity,
  CloudProvider,
  FinOpsAnalyzeRequest,
  FinOpsAnomaliesResponse,
  FinOpsAnomalyRequest,
  FinOpsBillingImportRequest,
  FinOpsForecastResponse,
  FinOpsImportResponse,
  FinOpsRecommendationsResponse,
  FinOpsSummaryResponse,
  ForecastMethod,
  OptimizationRisk,
  ResourceCategory,
} from "../types/api";
import { ApiClientError } from "../utils/errors";
import { apiRequest } from "./apiClient";

export const FINOPS_MAX_UPLOAD_BYTES = 2_097_152;
export const FINOPS_MAX_FORECAST_DAYS = 90;

export interface FinOpsSummaryQueryParams {
  dataset_id?: string;
  use_synthetic?: boolean;
  provider?: CloudProvider;
  account_id?: string;
  service_name?: string;
  region?: string;
  start_date?: string;
  end_date?: string;
}

export interface FinOpsAnomaliesQueryParams {
  dataset_id?: string;
  use_synthetic?: boolean;
  severity?: AnomalySeverity;
  service_name?: string;
  account_id?: string;
  region?: string;
  start_date?: string;
  end_date?: string;
  limit?: number;
}

export interface FinOpsForecastQueryParams {
  dataset_id?: string;
  use_synthetic?: boolean;
  horizon_days?: number;
  method?: ForecastMethod;
  service_name?: string;
  account_id?: string;
  region?: string;
}

export interface FinOpsRecommendationsQueryParams {
  use_synthetic?: boolean;
  provider?: CloudProvider;
  category?: ResourceCategory;
  region?: string;
  min_savings?: number;
  risk_limit?: OptimizationRisk;
  limit?: number;
}

function validateDateRange(startDate?: string, endDate?: string): void {
  if (startDate && endDate && startDate > endDate) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: "Start date must not be later than end date.",
    });
  }
}

export async function importFinOpsBilling(
  payload: FinOpsBillingImportRequest,
  signal?: AbortSignal,
): Promise<FinOpsImportResponse> {
  if (!payload.content || !payload.content.trim()) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: "Billing import content cannot be empty.",
    });
  }
  const encodedBytes = new TextEncoder().encode(payload.content).length;
  if (encodedBytes > FINOPS_MAX_UPLOAD_BYTES) {
    throw new ApiClientError({
      status: 413,
      code: "PAYLOAD_TOO_LARGE",
      message: `Billing payload (${encodedBytes} bytes) exceeds maximum allowed (${FINOPS_MAX_UPLOAD_BYTES} bytes).`,
    });
  }
  return apiRequest<FinOpsImportResponse>("/finops/billing/import", {
    method: "POST",
    body: payload,
    signal,
  });
}

export async function getFinOpsSummary(
  params: FinOpsSummaryQueryParams = {},
  signal?: AbortSignal,
): Promise<FinOpsSummaryResponse> {
  validateDateRange(params.start_date, params.end_date);
  const query = new URLSearchParams();
  if (params.dataset_id) query.set("dataset_id", params.dataset_id);
  if (params.use_synthetic) query.set("use_synthetic", "true");
  if (params.provider) query.set("provider", params.provider);
  if (params.account_id) query.set("account_id", params.account_id);
  if (params.service_name) query.set("service_name", params.service_name);
  if (params.region) query.set("region", params.region);
  if (params.start_date) query.set("start_date", params.start_date);
  if (params.end_date) query.set("end_date", params.end_date);
  const qs = query.toString();
  return apiRequest<FinOpsSummaryResponse>(qs ? `/finops/summary?${qs}` : "/finops/summary", {
    signal,
  });
}

export async function analyzeFinOpsCosts(
  payload: FinOpsAnalyzeRequest,
  signal?: AbortSignal,
): Promise<FinOpsSummaryResponse> {
  validateDateRange(payload.start_date, payload.end_date);
  return apiRequest<FinOpsSummaryResponse>("/finops/analyze", {
    method: "POST",
    body: payload,
    signal,
  });
}

export async function getFinOpsAnomalies(
  params: FinOpsAnomaliesQueryParams = {},
  signal?: AbortSignal,
): Promise<FinOpsAnomaliesResponse> {
  validateDateRange(params.start_date, params.end_date);
  const query = new URLSearchParams();
  if (params.dataset_id) query.set("dataset_id", params.dataset_id);
  if (params.use_synthetic) query.set("use_synthetic", "true");
  if (params.severity) query.set("severity", params.severity);
  if (params.service_name) query.set("service_name", params.service_name);
  if (params.account_id) query.set("account_id", params.account_id);
  if (params.region) query.set("region", params.region);
  if (params.start_date) query.set("start_date", params.start_date);
  if (params.end_date) query.set("end_date", params.end_date);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  const qs = query.toString();
  return apiRequest<FinOpsAnomaliesResponse>(
    qs ? `/finops/anomalies?${qs}` : "/finops/anomalies",
    { signal },
  );
}

export async function detectFinOpsAnomalies(
  payload: FinOpsAnomalyRequest,
  signal?: AbortSignal,
): Promise<FinOpsAnomaliesResponse> {
  validateDateRange(payload.start_date, payload.end_date);
  return apiRequest<FinOpsAnomaliesResponse>("/finops/anomalies/detect", {
    method: "POST",
    body: payload,
    signal,
  });
}

export async function getFinOpsForecast(
  params: FinOpsForecastQueryParams = {},
  signal?: AbortSignal,
): Promise<FinOpsForecastResponse> {
  if (
    params.horizon_days !== undefined &&
    (!Number.isInteger(params.horizon_days) ||
      params.horizon_days < 1 ||
      params.horizon_days > FINOPS_MAX_FORECAST_DAYS)
  ) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Forecast horizon must be an integer between 1 and ${FINOPS_MAX_FORECAST_DAYS} days.`,
    });
  }
  const query = new URLSearchParams();
  if (params.dataset_id) query.set("dataset_id", params.dataset_id);
  if (params.use_synthetic) query.set("use_synthetic", "true");
  if (params.horizon_days !== undefined) query.set("horizon_days", String(params.horizon_days));
  if (params.method) query.set("method", params.method);
  if (params.service_name) query.set("service_name", params.service_name);
  if (params.account_id) query.set("account_id", params.account_id);
  if (params.region) query.set("region", params.region);
  const qs = query.toString();
  return apiRequest<FinOpsForecastResponse>(qs ? `/finops/forecast?${qs}` : "/finops/forecast", {
    signal,
  });
}

export async function getFinOpsRecommendations(
  params: FinOpsRecommendationsQueryParams = {},
  signal?: AbortSignal,
): Promise<FinOpsRecommendationsResponse> {
  const query = new URLSearchParams();
  if (params.use_synthetic) query.set("use_synthetic", "true");
  if (params.provider) query.set("provider", params.provider);
  if (params.category) query.set("category", params.category);
  if (params.region) query.set("region", params.region);
  if (params.min_savings !== undefined) query.set("min_savings", String(params.min_savings));
  if (params.risk_limit) query.set("risk_limit", params.risk_limit);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  const qs = query.toString();
  return apiRequest<FinOpsRecommendationsResponse>(
    qs ? `/finops/recommendations?${qs}` : "/finops/recommendations",
    { signal },
  );
}
