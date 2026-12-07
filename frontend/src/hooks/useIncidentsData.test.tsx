import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { configureApiClientAuth } from "../services/apiClient";
import {
  makeSyntheticIncidentDetail,
  makeSyntheticIncidentEvidence,
  makeSyntheticIncidentList,
  makeSyntheticIncidentSummary,
} from "../test/incidentFixtures";
import { useIncidentDetail } from "./useIncidentDetail";
import { parseIncidentSearchParams, useIncidentsData } from "./useIncidentsData";

function wrapperWithRoute(initialEntry: string) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <MemoryRouter initialEntries={[initialEntry]}>{children}</MemoryRouter>;
  };
}

function createAbortableResponsePromise(signal?: AbortSignal | null) {
  let resolve!: (res: Response) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<Response>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  if (signal) {
    if (signal.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
    } else {
      signal.addEventListener(
        "abort",
        () => reject(new DOMException("Aborted", "AbortError")),
        { once: true },
      );
    }
  }
  return { promise, resolve, reject };
}

describe("useIncidentsData and useIncidentDetail cancellation & concurrency", () => {
  afterEach(() => {
    configureApiClientAuth({ getCsrfToken: () => null, onUnauthorized: () => {} });
  });

  it("strictly validates URL search params and normalizes NaN offsets", async () => {
    const parsed = parseIncidentSearchParams(
      new URLSearchParams({
        limit: "20abc",
        offset: "-5",
        q: "q".repeat(150),
        component: "c".repeat(150),
        since: "2026-12-07T10:00:00Z",
        until: "2026-12-07T08:00:00Z",
      }),
    );
    expect(parsed.limit).toBe(20);
    expect(parsed.offset).toBe(0);
    expect(parsed.q.length).toBe(128);
    expect(parsed.component.length).toBe(128);
    expect(parsed.since).toBe("2026-12-07T10:00:00Z");
    expect(parsed.until).toBe("");

    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify(makeSyntheticIncidentList()), { status: 200 })),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useIncidentsData(), {
      reactStrictMode: true,
      wrapper: wrapperWithRoute("/incidents?offset=20"),
    });

    await waitFor(() => {
      expect(result.current.incidents.data?.items).toHaveLength(2);
    });

    act(() => {
      result.current.setOffset(Number.NaN);
    });
    expect(result.current.filters.offset).toBe(0);
  });

  it("aborts earlier list requests and ignores stale out-of-order responses", async () => {
    let resolveSlow!: (res: Response) => void;
    let firstSignal: AbortSignal | null | undefined;

    const slowPromise = new Promise<Response>((resolve) => {
      resolveSlow = resolve;
    });

    const staleList = makeSyntheticIncidentList({
      items: [makeSyntheticIncidentSummary({ incident_id: "INC-STALE-01", title: "Stale item" })],
      total: 1,
    });
    const freshList = makeSyntheticIncidentList({
      items: [makeSyntheticIncidentSummary({ incident_id: "INC-FRESH-02", title: "Fresh item" })],
      total: 1,
    });

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.includes("severity=CRITICAL")) {
        return Promise.resolve(new Response(JSON.stringify(freshList), { status: 200 }));
      }
      firstSignal = init?.signal;
      return slowPromise;
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useIncidentsData(), {
      wrapper: wrapperWithRoute("/incidents"),
    });

    expect(firstSignal).toBeDefined();
    expect(firstSignal?.aborted).toBe(false);

    act(() => {
      result.current.updateFilters({ severity: "CRITICAL" });
    });

    expect(firstSignal?.aborted).toBe(true);

    await waitFor(() => {
      expect(result.current.incidents.data?.items[0]?.incident_id).toBe("INC-FRESH-02");
    });

    await act(async () => {
      resolveSlow(new Response(JSON.stringify(staleList), { status: 200 }));
      await Promise.resolve();
    });

    expect(result.current.incidents.data?.items[0]?.incident_id).toBe("INC-FRESH-02");
  });

  it("prevents stale Refresh GET from overwriting newer mutation and sends updated expected_version", async () => {
    configureApiClientAuth({ getCsrfToken: () => "csrf-race", onUnauthorized: vi.fn() });

    const v1Detail = makeSyntheticIncidentDetail({ version: 1, status: "DETECTED" });
    const v2Acked = makeSyntheticIncidentDetail({
      version: 2,
      status: "DETECTED",
      acknowledged_by: "op_user",
      acknowledged_at: "2026-12-07T09:00:00Z",
    });
    const v3Resolved = makeSyntheticIncidentDetail({
      version: 3,
      status: "RESOLVED",
      acknowledged_by: "op_user",
      acknowledged_at: "2026-12-07T09:00:00Z",
      resolved_by: "op_user",
      resolved_at: "2026-12-07T09:05:00Z",
    });
    const evPayload = makeSyntheticIncidentEvidence();

    let detailGetCount = 0;
    let resolveSlowRefresh!: (res: Response) => void;
    let refreshSignal: AbortSignal | null | undefined;
    let lastResolveBody: unknown = null;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.endsWith("/evidence?limit=20&offset=0")) {
        return Promise.resolve(new Response(JSON.stringify(evPayload), { status: 200 }));
      }
      if (input.endsWith("/acknowledge") && init?.method === "POST") {
        return Promise.resolve(new Response(JSON.stringify(v2Acked), { status: 200 }));
      }
      if (input.endsWith("/resolve") && init?.method === "POST") {
        lastResolveBody = JSON.parse(String(init.body));
        return Promise.resolve(new Response(JSON.stringify(v3Resolved), { status: 200 }));
      }
      if (input.endsWith("/INC-RACE-01") && init?.method === "GET") {
        detailGetCount += 1;
        if (detailGetCount === 1) {
          return Promise.resolve(new Response(JSON.stringify(v1Detail), { status: 200 }));
        }
        refreshSignal = init.signal;
        return new Promise<Response>((resolve) => {
          resolveSlowRefresh = resolve;
        });
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useIncidentDetail("INC-RACE-01"), {
      wrapper: wrapperWithRoute("/incidents/INC-RACE-01"),
    });

    await waitFor(() => {
      expect(result.current.detail.data?.version).toBe(1);
    });

    // Trigger manual refresh (slow v1 GET in flight)
    act(() => {
      void result.current.refreshDetail();
    });
    expect(refreshSignal?.aborted).toBe(false);

    // Acknowledge completes first -> aborts slow refresh and sets v2
    await act(async () => {
      expect(await result.current.acknowledge("Investigating")).toBe(true);
    });

    expect(refreshSignal?.aborted).toBe(true);
    expect(result.current.detail.data?.version).toBe(2);

    // Resolve slow GET late -> ignored cleanly
    await act(async () => {
      resolveSlowRefresh(new Response(JSON.stringify(v1Detail), { status: 200 }));
      await Promise.resolve();
    });

    expect(result.current.detail.data?.version).toBe(2);
    expect(result.current.detail.data?.acknowledged_by).toBe("op_user");

    // Next lifecycle action uses latest expected_version=2
    await act(async () => {
      expect(await result.current.resolve("Fixed")).toBe(true);
    });
    expect(lastResolveBody).toEqual({ resolution_summary: "Fixed", expected_version: 2 });
    expect(result.current.detail.data?.version).toBe(3);
  });

  it("holds activeAction lock across 409 reconciliation until latest detail arrives", async () => {
    configureApiClientAuth({ getCsrfToken: () => "csrf-409", onUnauthorized: vi.fn() });

    const initialDetail = makeSyntheticIncidentDetail({ version: 1, status: "DETECTED" });
    const latestServerDetail = makeSyntheticIncidentDetail({ version: 2, status: "RESOLVED" });
    const evPayload = makeSyntheticIncidentEvidence();

    let resolveAck!: (res: Response) => void;
    let resolveReconcile!: (res: Response) => void;
    let detailCallCount = 0;
    let ackCallCount = 0;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.endsWith("/evidence?limit=20&offset=0")) {
        return Promise.resolve(new Response(JSON.stringify(evPayload), { status: 200 }));
      }
      if (input.endsWith("/acknowledge") && init?.method === "POST") {
        ackCallCount += 1;
        return new Promise<Response>((resolve) => {
          resolveAck = resolve;
        });
      }
      if (input.endsWith("/INC-20261207-0001")) {
        detailCallCount += 1;
        if (detailCallCount === 1) {
          return Promise.resolve(new Response(JSON.stringify(initialDetail), { status: 200 }));
        }
        return new Promise<Response>((resolve) => {
          resolveReconcile = resolve;
        });
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useIncidentDetail("INC-20261207-0001"), {
      wrapper: wrapperWithRoute("/incidents/INC-20261207-0001"),
    });

    await waitFor(() => {
      expect(result.current.detail.data?.version).toBe(1);
    });

    let p1!: Promise<boolean>;
    let p2!: Promise<boolean>;
    act(() => {
      p1 = result.current.acknowledge("Investigating");
      p2 = result.current.acknowledge("Duplicate click");
    });

    expect(ackCallCount).toBe(1);
    expect(await p2).toBe(false);
    expect(result.current.detail.data?.acknowledged_at).toBeNull();

    // Return 409 -> action lock remains held while reconcile GET is still pending
    await act(async () => {
      resolveAck(
        new Response(
          JSON.stringify({
            error: {
              code: "CONCURRENCY_CONFLICT",
              message: "Version conflict: expected 1, found 2",
              request_id: "req-409",
            },
          }),
          { status: 409 },
        ),
      );
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(result.current.actionError?.code).toBe("CONCURRENCY_CONFLICT");
      expect(result.current.activeAction).toBe("acknowledge");
    });

    // Duplicate mutation attempted during 409 reconciliation is still blocked
    expect(await result.current.resolve("Stale")).toBe(false);

    // Finish reconciliation GET -> activeAction clears and detail updates to v2 RESOLVED
    await act(async () => {
      resolveReconcile(new Response(JSON.stringify(latestServerDetail), { status: 200 }));
      expect(await p1).toBe(false);
    });

    await waitFor(() => {
      expect(result.current.activeAction).toBeNull();
      expect(result.current.detail.data?.version).toBe(2);
      expect(result.current.detail.data?.status).toBe("RESOLVED");
    });
  });

  it("aborts prior evidence pages on rapid offset changes and aborts requests on incidentId switch", async () => {
    configureApiClientAuth({ getCsrfToken: () => "csrf-ev", onUnauthorized: vi.fn() });

    let slowEvSignal: AbortSignal | null | undefined;
    let resolveSlowEv!: (res: Response) => void;
    let inc1RefreshSignal: AbortSignal | null | undefined;
    let inc1EvPendingSignal: AbortSignal | null | undefined;
    let inc1DetailCalls = 0;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.endsWith("/INC-1")) {
        inc1DetailCalls += 1;
        if (inc1DetailCalls === 1) {
          return Promise.resolve(
            new Response(JSON.stringify(makeSyntheticIncidentDetail({ incident_id: "INC-1" })), {
              status: 200,
            }),
          );
        }
        inc1RefreshSignal = init?.signal;
        return new Promise<Response>(() => {});
      }
      if (input.endsWith("/INC-1/evidence?limit=20&offset=0")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeSyntheticIncidentEvidence({ incident_id: "INC-1", total: 60 })),
            { status: 200 },
          ),
        );
      }
      if (input.endsWith("/INC-1/evidence?limit=20&offset=20")) {
        slowEvSignal = init?.signal;
        return new Promise<Response>((resolve) => {
          resolveSlowEv = resolve;
        });
      }
      if (input.endsWith("/INC-1/evidence?limit=20&offset=40")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticIncidentEvidence({
                incident_id: "INC-1",
                offset: 40,
                total: 60,
                catalog_entries: [{ evidence_id: "EVID-40", summary: "Offset 40 item" }],
              }),
            ),
            { status: 200 },
          ),
        );
      }
      if (input.endsWith("/INC-1/evidence?limit=20&offset=50")) {
        inc1EvPendingSignal = init?.signal;
        return new Promise<Response>(() => {});
      }
      if (input.endsWith("/INC-2")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticIncidentDetail({ incident_id: "INC-2" })), {
            status: 200,
          }),
        );
      }
      if (input.endsWith("/INC-2/evidence?limit=20&offset=0")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeSyntheticIncidentEvidence({ incident_id: "INC-2", total: 1 })),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result, rerender } = renderHook(
      ({ id }: { id: string }) => useIncidentDetail(id),
      {
        initialProps: { id: "INC-1" },
        wrapper: wrapperWithRoute("/incidents/INC-1"),
      },
    );

    await waitFor(() => {
      expect(result.current.evidence.data?.total).toBe(60);
    });

    // Rapidly request offset 20 then offset 40 -> offset 20 aborts and late response is ignored
    act(() => {
      result.current.setEvidenceOffset(20);
      result.current.setEvidenceOffset(40);
    });
    expect(slowEvSignal?.aborted).toBe(true);

    await waitFor(() => {
      expect(result.current.evidence.data?.offset).toBe(40);
    });

    await act(async () => {
      resolveSlowEv(
        new Response(
          JSON.stringify(makeSyntheticIncidentEvidence({ incident_id: "INC-1", offset: 20 })),
          { status: 200 },
        ),
      );
      await Promise.resolve();
    });
    expect(result.current.evidence.data?.offset).toBe(40);

    // Trigger in-flight detail refresh + evidence load, then switch incidentId -> both abort cleanly
    act(() => {
      void result.current.refreshDetail();
      result.current.setEvidenceOffset(50);
    });
    expect(inc1RefreshSignal?.aborted).toBe(false);
    expect(inc1EvPendingSignal?.aborted).toBe(false);

    rerender({ id: "INC-2" });
    expect(inc1RefreshSignal?.aborted).toBe(true);
    expect(inc1EvPendingSignal?.aborted).toBe(true);
    await waitFor(() => {
      expect(result.current.detail.data?.incident_id).toBe("INC-2");
    });

    // Non-finite evidence offset clamps cleanly to 0
    act(() => {
      result.current.setEvidenceOffset(Number.NaN);
    });
    await waitFor(() => {
      expect(result.current.evidenceOffset).toBe(0);
    });
  });

  it("resets detail.loading when mutation aborts Refresh and fails with 403, 500, or NETWORK_ERROR, and newer Refresh cannot be cleared by older cleanup", async () => {
    configureApiClientAuth({ getCsrfToken: () => "csrf-fail-recover", onUnauthorized: vi.fn() });

    const v1 = makeSyntheticIncidentDetail({ incident_id: "INC-ERR-1", version: 1, status: "DETECTED" });
    const v1Fresh = makeSyntheticIncidentDetail({
      incident_id: "INC-ERR-1",
      version: 1,
      status: "DETECTED",
      title: "Latest after recovery refresh",
    });
    const ev = makeSyntheticIncidentEvidence({ incident_id: "INC-ERR-1" });

    let detailGetCount = 0;
    const refreshSignals: Array<AbortSignal | null | undefined> = [];
    let olderConcurrentSettled = false;
    let secondRefresh!: ReturnType<typeof createAbortableResponsePromise>;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.endsWith("/evidence?limit=20&offset=0")) {
        return Promise.resolve(new Response(JSON.stringify(ev), { status: 200 }));
      }
      if (input.endsWith("/acknowledge") && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: { code: "FORBIDDEN", message: "Forbidden ack", request_id: "r403" },
            }),
            { status: 403 },
          ),
        );
      }
      if (input.endsWith("/INC-ERR-1") && init?.method === "PATCH") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: { code: "INTERNAL_ERROR", message: "Patch 500", request_id: "r500" },
            }),
            { status: 500 },
          ),
        );
      }
      if (input.endsWith("/resolve") && init?.method === "POST") {
        return Promise.reject(new TypeError("Network offline"));
      }
      if (input.endsWith("/INC-ERR-1") && init?.method === "GET") {
        detailGetCount += 1;
        if (detailGetCount === 1) {
          return Promise.resolve(new Response(JSON.stringify(v1), { status: 200 }));
        }
        refreshSignals.push(init.signal);
        if (detailGetCount === 5) {
          // Concurrent refresh test: older refresh genuinely rejects on AbortSignal so catch/finally runs
          const older = createAbortableResponsePromise(init.signal);
          return older.promise.finally(() => {
            olderConcurrentSettled = true;
          });
        }
        if (detailGetCount === 6) {
          secondRefresh = createAbortableResponsePromise(init.signal);
          return secondRefresh.promise;
        }
        return createAbortableResponsePromise(init.signal).promise;
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useIncidentDetail("INC-ERR-1"), {
      wrapper: wrapperWithRoute("/incidents/INC-ERR-1"),
    });

    await waitFor(() => {
      expect(result.current.detail.data?.version).toBe(1);
    });

    // 1. Refresh in-flight -> Acknowledge -> 403
    act(() => {
      void result.current.refreshDetail();
    });
    expect(result.current.detail.loading).toBe(true);
    await act(async () => {
      expect(await result.current.acknowledge("Try")).toBe(false);
    });
    expect(refreshSignals[0]?.aborted).toBe(true);
    expect(result.current.detail.loading).toBe(false);
    expect(result.current.actionError?.code).toBe("FORBIDDEN");

    // 2. Refresh in-flight -> Update status -> 500
    act(() => {
      void result.current.refreshDetail();
    });
    expect(result.current.detail.loading).toBe(true);
    await act(async () => {
      expect(await result.current.changeStatus("INVESTIGATING", "Try patch")).toBe(false);
    });
    expect(refreshSignals[1]?.aborted).toBe(true);
    expect(result.current.detail.loading).toBe(false);
    expect(result.current.actionError?.code).toBe("INTERNAL_ERROR");

    // 3. Refresh in-flight -> Resolve -> NETWORK_ERROR
    act(() => {
      void result.current.refreshDetail();
    });
    expect(result.current.detail.loading).toBe(true);
    await act(async () => {
      expect(await result.current.resolve("Try resolve")).toBe(false);
    });
    expect(refreshSignals[2]?.aborted).toBe(true);
    expect(result.current.detail.loading).toBe(false);
    expect(result.current.actionError?.code).toBe("NETWORK_ERROR");

    // 4. Concurrent Refresh calls: older request's abort cleanup runs and cannot clear newer loading=true
    act(() => {
      void result.current.refreshDetail();
      void result.current.refreshDetail();
    });
    expect(refreshSignals[3]?.aborted).toBe(true);
    expect(refreshSignals[4]?.aborted).toBe(false);
    await waitFor(() => {
      expect(olderConcurrentSettled).toBe(true);
    });
    expect(result.current.detail.loading).toBe(true);

    await act(async () => {
      secondRefresh.resolve(new Response(JSON.stringify(v1Fresh), { status: 200 }));
    });
    await waitFor(() => {
      expect(result.current.detail.loading).toBe(false);
      expect(result.current.detail.data?.title).toBe("Latest after recovery refresh");
    });
  });

  it("handles React StrictMode double-mount cleanly for useIncidentDetail", async () => {
    const strictDetail = makeSyntheticIncidentDetail({ incident_id: "INC-STRICT-1", version: 2 });
    const strictEvidence = makeSyntheticIncidentEvidence({ incident_id: "INC-STRICT-1" });
    const detailSignals: Array<AbortSignal | null | undefined> = [];

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.endsWith("/INC-STRICT-1/evidence?limit=20&offset=0")) {
        return Promise.resolve(new Response(JSON.stringify(strictEvidence), { status: 200 }));
      }
      if (input.endsWith("/INC-STRICT-1")) {
        detailSignals.push(init?.signal);
        if (detailSignals.length === 1) {
          return createAbortableResponsePromise(init?.signal).promise;
        }
        return Promise.resolve(new Response(JSON.stringify(strictDetail), { status: 200 }));
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useIncidentDetail("INC-STRICT-1"), {
      reactStrictMode: true,
      wrapper: wrapperWithRoute("/incidents/INC-STRICT-1"),
    });

    expect(detailSignals).toHaveLength(2);
    expect(detailSignals[0]?.aborted).toBe(true);
    expect(detailSignals[1]?.aborted).toBe(false);
    await waitFor(() => {
      expect(result.current.detail.error).toBeNull();
      expect(result.current.detail.loading).toBe(false);
      expect(result.current.detail.data?.version).toBe(2);
      expect(result.current.evidence.data?.incident_id).toBe("INC-STRICT-1");
    });
  });

  it("aborts in-flight mutation when incidentId switches and releases lock if 409 reconcile GET fails", async () => {
    configureApiClientAuth({ getCsrfToken: () => "csrf-edge", onUnauthorized: vi.fn() });

    const incA = makeSyntheticIncidentDetail({ incident_id: "INC-A", version: 1, status: "DETECTED" });
    const incB = makeSyntheticIncidentDetail({ incident_id: "INC-B", version: 1, status: "DETECTED" });

    let incAAckSignal: AbortSignal | null | undefined;
    let incBAckCalls = 0;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.endsWith("/evidence?limit=20&offset=0")) {
        return Promise.resolve(new Response(JSON.stringify(makeSyntheticIncidentEvidence()), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-A" && init?.method === "GET") {
        return Promise.resolve(new Response(JSON.stringify(incA), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-A/acknowledge" && init?.method === "POST") {
        incAAckSignal = init.signal;
        return createAbortableResponsePromise(init.signal).promise;
      }
      if (input === "/api/v1/incidents/INC-B" && init?.method === "GET") {
        incBAckCalls += 1;
        if (incBAckCalls === 1) {
          return Promise.resolve(new Response(JSON.stringify(incB), { status: 200 }));
        }
        // Failed 409 reconciliation GET
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: { code: "BACKEND_DOWN", message: "Reconcile GET failed", request_id: "req-rec" },
            }),
            { status: 500 },
          ),
        );
      }
      if (input === "/api/v1/incidents/INC-B/acknowledge" && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: { code: "CONCURRENCY_CONFLICT", message: "Stale v1", request_id: "req-409" },
            }),
            { status: 409 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result, rerender } = renderHook(
      ({ id }: { id: string }) => useIncidentDetail(id),
      {
        initialProps: { id: "INC-A" },
        wrapper: wrapperWithRoute("/incidents/INC-A"),
      },
    );

    await waitFor(() => {
      expect(result.current.detail.data?.incident_id).toBe("INC-A");
    });

    let pendingMut!: Promise<boolean>;
    act(() => {
      pendingMut = result.current.acknowledge("Mid-flight ack");
    });
    expect(result.current.activeAction).toBe("acknowledge");

    rerender({ id: "INC-B" });
    expect(incAAckSignal?.aborted).toBe(true);
    expect(await pendingMut).toBe(false);
    expect(result.current.activeAction).toBeNull();

    await waitFor(() => {
      expect(result.current.detail.data?.incident_id).toBe("INC-B");
    });

    // Trigger 409 whose subsequent reconcile GET fails 500 -> activeAction must still release
    await act(async () => {
      expect(await result.current.acknowledge("409 + fail")).toBe(false);
    });
    expect(result.current.activeAction).toBeNull();
    expect(result.current.actionError?.code).toBe("CONCURRENCY_CONFLICT");
    expect(result.current.detail.error?.code).toBe("BACKEND_DOWN");
    expect(result.current.detail.loading).toBe(false);
  });
});
