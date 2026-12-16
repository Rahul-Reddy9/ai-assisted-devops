import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/AuthProvider";
import { AppRoutes } from "../routes/router";

function renderFinOpsRoute() {
  return render(
    <MemoryRouter initialEntries={["/finops"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

const EMPTY_SUMMARY = {
  dataset_id: null,
  source: "empty",
  summary: {
    total_cost: 0,
    gross_cost: 0,
    credit_cost: 0,
    currency: "USD",
    period_start: null,
    period_end: null,
    total_records: 0,
    service_costs: {},
    account_costs: {},
    region_costs: {},
    daily_costs: {},
    monthly_costs: {},
    top_resources: [],
  },
};

const EMPTY_ANOMALIES = {
  dataset_id: null,
  source: "empty",
  insufficient_data: true,
  summary: {
    total_anomalies: 0,
    total_excess_spend: 0,
    currency: "USD",
    anomalies_by_severity: {},
    anomalies_by_service: {},
    period_start: null,
    period_end: null,
    anomalies: [],
  },
};

const EMPTY_FORECAST = {
  dataset_id: null,
  source: "empty",
  horizon_days: 30,
  method: "linear_regression",
  insufficient_data: true,
  summary: {
    forecast_id: "FCST-00000000",
    currency: "USD",
    horizon_days: 30,
    forecast_start_date: "2026-12-16",
    forecast_end_date: "2027-01-15",
    total_projected_cost: 0,
    total_p10_cost: 0,
    total_p90_cost: 0,
    daily_average_cost: 0,
    trend: "stable",
    method: "linear_regression",
    confidence_level: 0.9,
    historical_days_analyzed: 0,
    forecast: {
      forecast_id: "FCST-00000000",
      generated_at: "2026-12-16T00:00:00Z",
      target_dimension: "total",
      days_projected: 30,
      method: "linear_regression",
      total_projected_spend: 0,
      total_p10_spend: 0,
      total_p90_spend: 0,
      currency: "USD",
      confidence_level: 0.9,
      historical_data_points: 0,
      trend: "stable",
      points: [],
      evaluation_metrics: {},
      supporting_evidence: [],
      insufficient_data: true,
      message: "Insufficient historical data.",
    },
  },
  forecast: {
    forecast_id: "FCST-00000000",
    generated_at: "2026-12-16T00:00:00Z",
    target_dimension: "total",
    days_projected: 30,
    method: "linear_regression",
    total_projected_spend: 0,
    total_p10_spend: 0,
    total_p90_spend: 0,
    currency: "USD",
    confidence_level: 0.9,
    historical_data_points: 0,
    trend: "stable",
    points: [],
    evaluation_metrics: {},
    supporting_evidence: [],
    insufficient_data: true,
    message: "Insufficient historical data.",
  },
};

const EMPTY_RECS = {
  source: "empty",
  inventory_available: false,
  provider: null,
  category: null,
  risk_limit: null,
  summary: {
    total_monthly_savings: 0,
    total_annual_savings: 0,
    guaranteed_monthly_savings: 0,
    estimated_monthly_savings: 0,
    currency: "USD",
    recommendations_count: 0,
    recommendations_by_action: {},
    recommendations_by_risk: {},
    recommendations: [],
  },
};

describe("FinOpsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders empty state and read-only viewer restrictions, and handles error/retry", async () => {
    const user = userEvent.setup({ delay: null });
    let failFirstSummary = true;

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: string) => {
        if (input === "/api/v1/auth/me") {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                user: {
                  id: "u-v",
                  username: "viewer1",
                  role: "viewer",
                  permissions: ["finops:read"],
                  is_active: true,
                },
                csrf_token: "csrf-v",
                expires_at: "2026-12-17T00:00:00Z",
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/finops/summary")) {
          if (failFirstSummary) {
            failFirstSummary = false;
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  error: {
                    code: "INTERNAL_SERVER_ERROR",
                    message: "Temporary error",
                    request_id: "req-fin-500",
                  },
                }),
                { status: 500 },
              ),
            );
          }
          return Promise.resolve(new Response(JSON.stringify(EMPTY_SUMMARY), { status: 200 }));
        }
        if (input.startsWith("/api/v1/finops/anomalies")) {
          return Promise.resolve(new Response(JSON.stringify(EMPTY_ANOMALIES), { status: 200 }));
        }
        if (input.startsWith("/api/v1/finops/forecast")) {
          return Promise.resolve(new Response(JSON.stringify(EMPTY_FORECAST), { status: 200 }));
        }
        if (input.startsWith("/api/v1/finops/recommendations")) {
          return Promise.resolve(new Response(JSON.stringify(EMPTY_RECS), { status: 200 }));
        }
        return Promise.resolve(new Response("Not found", { status: 404 }));
      }),
    );

    renderFinOpsRoute();

    await waitFor(() => {
      expect(screen.getByText("Failed to load FinOps overview")).toBeInTheDocument();
    });
    expect(screen.getByText("Read-only access")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(screen.getByText("No billing dataset loaded")).toBeInTheDocument();
    });

    await user.click(screen.getByRole("tab", { name: "Billing Import" }));
    expect(screen.getByText(/Importing billing data requires/i)).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Anomaly Detection" }));
    expect(
      screen.getByText(/Insufficient historical observation days/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Forecast" }));
    expect(screen.getByText("No forecast points available")).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Recommendations" }));
    expect(screen.getByText("Resource inventory & utilization unavailable")).toBeInTheDocument();
  });

  it("supports operator billing import, cost analysis, and labeled synthetic demo mode", async () => {
    const user = userEvent.setup({ delay: null });
    let imported = false;

    const importedSummary = {
      dataset_id: "fin_ds_abc123456789",
      source: "imported",
      summary: {
        ...EMPTY_SUMMARY.summary,
        total_cost: 120.5,
        gross_cost: 120.5,
        total_records: 1,
        service_costs: { AmazonEC2: 120.5 },
        account_costs: { "111122223333": 120.5 },
      },
    };

    const syntheticRecs = {
      ...EMPTY_RECS,
      source: "synthetic_demo",
      inventory_available: true,
      summary: {
        ...EMPTY_RECS.summary,
        total_monthly_savings: 45.0,
        recommendations_count: 1,
        recommendations: [
          {
            recommendation_id: "REC-OPT-1",
            resource_id: "i-idle-01",
            service_name: "AmazonEC2",
            action: "DOWNSIZE",
            risk: "LOW",
            current_cost_monthly: 90.0,
            projected_cost_monthly: 45.0,
            estimated_monthly_savings: 45.0,
            confidence_score: 0.92,
            evidence: ["Avg CPU 2.1% over 14 days"],
            recommended_specs: "t3.large -> t3.medium",
            currency: "USD",
            is_guaranteed: false,
          },
        ],
      },
    };

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: string, init?: RequestInit) => {
        if (input === "/api/v1/auth/me") {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                user: {
                  id: "u-op",
                  username: "op1",
                  role: "operator",
                  permissions: ["finops:read", "finops:analyze"],
                  is_active: true,
                },
                csrf_token: "csrf-op",
                expires_at: "2026-12-17T00:00:00Z",
              }),
              { status: 200 },
            ),
          );
        }
        if (input === "/api/v1/finops/billing/import" && init?.method === "POST") {
          imported = true;
          return Promise.resolve(
            new Response(
              JSON.stringify({
                dataset: {
                  dataset_id: "fin_ds_abc123456789",
                  dataset_name: "dec_csv",
                  source: "imported",
                  detected_schema: "generic",
                  record_count: 1,
                  currency: "USD",
                  period_start: null,
                  period_end: null,
                  created_at: "2026-12-16T00:00:00Z",
                },
                summary: importedSummary.summary,
              }),
              { status: 200 },
            ),
          );
        }
        if (input === "/api/v1/finops/analyze" && init?.method === "POST") {
          return Promise.resolve(new Response(JSON.stringify(importedSummary), { status: 200 }));
        }
        if (input.startsWith("/api/v1/finops/summary")) {
          if (input.includes("use_synthetic=true")) {
            return Promise.resolve(
              new Response(
                JSON.stringify({ ...importedSummary, dataset_id: null, source: "synthetic_demo" }),
                { status: 200 },
              ),
            );
          }
          return Promise.resolve(
            new Response(JSON.stringify(imported ? importedSummary : EMPTY_SUMMARY), {
              status: 200,
            }),
          );
        }
        if (input.startsWith("/api/v1/finops/anomalies")) {
          return Promise.resolve(new Response(JSON.stringify(EMPTY_ANOMALIES), { status: 200 }));
        }
        if (input.startsWith("/api/v1/finops/forecast")) {
          return Promise.resolve(new Response(JSON.stringify(EMPTY_FORECAST), { status: 200 }));
        }
        if (input.startsWith("/api/v1/finops/recommendations")) {
          const body = input.includes("use_synthetic=true") ? syntheticRecs : EMPTY_RECS;
          return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
        }
        return Promise.resolve(new Response("Not found", { status: 404 }));
      }),
    );

    renderFinOpsRoute();

    await waitFor(() => {
      expect(screen.getByText("No billing dataset loaded")).toBeInTheDocument();
    });

    // Import billing data
    await user.click(screen.getByRole("tab", { name: "Billing Import" }));
    await user.type(
      screen.getByLabelText("Billing Payload"),
      "provider,cost\naws,120.5",
    );
    await user.click(screen.getByRole("button", { name: "Import Billing Data" }));

    await waitFor(() => {
      expect(screen.getByText("Top Services")).toBeInTheDocument();
    });
    expect(screen.getByText("AmazonEC2")).toBeInTheDocument();

    // Run cost analysis
    await user.click(screen.getByRole("tab", { name: "Cost Analysis" }));
    await user.click(screen.getByRole("button", { name: "Run Analysis" }));
    await waitFor(() => {
      expect(screen.getByText("Matched Records")).toBeInTheDocument();
    });

    // Toggle Synthetic Demo and verify labeled recommendations
    await user.click(screen.getByRole("button", { name: "Load Synthetic Demo" }));
    await waitFor(() => {
      expect(screen.getByText("synthetic_demo (Sample Data)")).toBeInTheDocument();
    });
    await user.click(screen.getByRole("tab", { name: "Recommendations" }));
    expect(screen.getByText("Source: synthetic_demo")).toBeInTheDocument();
    expect(screen.getByText("i-idle-01")).toBeInTheDocument();
  });
});
