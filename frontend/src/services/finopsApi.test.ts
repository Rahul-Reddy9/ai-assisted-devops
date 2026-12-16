import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { configureApiClientAuth } from "./apiClient";
import {
  analyzeFinOpsCosts,
  detectFinOpsAnomalies,
  FINOPS_MAX_UPLOAD_BYTES,
  getFinOpsAnomalies,
  getFinOpsForecast,
  getFinOpsRecommendations,
  getFinOpsSummary,
  importFinOpsBilling,
} from "./finopsApi";

describe("finopsApi", () => {
  beforeEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => "csrf-finops-123",
      onUnauthorized: vi.fn(),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("calls all 7 FinOps endpoints with expected methods, paths, query params, and CSRF header", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 })),
    );
    vi.stubGlobal("fetch", fetchMock);

    await importFinOpsBilling({
      file_format: "csv",
      content: "provider,cost\naws,10",
      dataset_name: "dec",
    });
    await getFinOpsSummary({ dataset_id: "fin_ds_1", provider: "aws", start_date: "2026-12-01" });
    await analyzeFinOpsCosts({ use_synthetic: true, provider: "gcp" });
    await getFinOpsAnomalies({ dataset_id: "fin_ds_1", severity: "HIGH", limit: 10 });
    await detectFinOpsAnomalies({ use_synthetic: true, z_score_threshold: 2.0 });
    await getFinOpsForecast({ use_synthetic: true, horizon_days: 14, method: "linear_regression" });
    await getFinOpsRecommendations({ use_synthetic: true, risk_limit: "LOW", limit: 5 });

    const calls = fetchMock.mock.calls as [string, RequestInit][];
    const [c0, c1, c2, c3, c4, c5, c6] = calls;
    expect(c0![0]).toBe("/api/v1/finops/billing/import");
    expect(c0![1].method).toBe("POST");
    expect((c0![1].headers as Headers).get("X-CSRF-Token")).toBe("csrf-finops-123");

    expect(c1![0]).toBe(
      "/api/v1/finops/summary?dataset_id=fin_ds_1&provider=aws&start_date=2026-12-01",
    );
    expect(c1![1].method).toBe("GET");

    expect(c2![0]).toBe("/api/v1/finops/analyze");
    expect(c2![1].method).toBe("POST");

    expect(c3![0]).toBe("/api/v1/finops/anomalies?dataset_id=fin_ds_1&severity=HIGH&limit=10");
    expect(c4![0]).toBe("/api/v1/finops/anomalies/detect");
    expect(c5![0]).toBe(
      "/api/v1/finops/forecast?use_synthetic=true&horizon_days=14&method=linear_regression",
    );
    expect(c6![0]).toBe(
      "/api/v1/finops/recommendations?use_synthetic=true&risk_limit=LOW&limit=5",
    );
  });

  it("validates empty content, oversize imports, date ranges, and forecast horizon locally", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      importFinOpsBilling({ file_format: "csv", content: "   " }),
    ).rejects.toMatchObject({ status: 422, code: "VALIDATION_ERROR" });

    await expect(
      importFinOpsBilling({
        file_format: "csv",
        content: "x".repeat(FINOPS_MAX_UPLOAD_BYTES + 1),
      }),
    ).rejects.toMatchObject({ status: 413, code: "PAYLOAD_TOO_LARGE" });

    await expect(
      getFinOpsSummary({ start_date: "2026-12-10", end_date: "2026-12-01" }),
    ).rejects.toMatchObject({ status: 422 });

    await expect(getFinOpsForecast({ horizon_days: 0 })).rejects.toMatchObject({ status: 422 });
    await expect(getFinOpsForecast({ horizon_days: 91 })).rejects.toMatchObject({ status: 422 });

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("propagates 401, 403, 404, 413, and 422 API errors cleanly", async () => {
    const statuses = [401, 403, 404, 413, 422];
    const fetchMock = vi.fn();
    for (const status of statuses) {
      fetchMock.mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: `ERR_${status}`,
              message: `Error ${status}`,
              request_id: `req-${status}`,
            },
          }),
          { status },
        ),
      );
    }
    vi.stubGlobal("fetch", fetchMock);

    for (const status of statuses) {
      await expect(getFinOpsSummary()).rejects.toMatchObject({
        status,
        code: `ERR_${status}`,
        requestId: `req-${status}`,
      });
    }
  });
});
