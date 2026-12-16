import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { configureApiClientAuth } from "./apiClient";
import {
  deleteKnowledgeDocument,
  getKnowledgeDocument,
  getKnowledgeJobStatus,
  getKnowledgeStats,
  ingestKnowledgeText,
  listKnowledgeCollections,
  listKnowledgeDocuments,
  queryKnowledge,
  searchKnowledge,
  uploadKnowledgeDocument,
} from "./knowledgeApi";

describe("knowledgeApi", () => {
  beforeEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => "csrf-knowledge-123",
      onUnauthorized: vi.fn(),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("lists documents, gets details, stats, collections, and job status", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], total: 0, limit: 50, offset: 0 }), {
          status: 200,
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ document_id: "doc_1", status: "READY" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ active_documents: 1 }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: "job_1", status: "succeeded" }), { status: 200 }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await listKnowledgeDocuments({ collection: "ops_docs", status: "READY", q: "pod" });
    await getKnowledgeDocument("doc_1");
    await getKnowledgeStats("ops_docs");
    await listKnowledgeCollections("ops_docs");
    await getKnowledgeJobStatus("job_1");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/knowledge/documents?collection=ops_docs&status=READY&q=pod",
      expect.objectContaining({ method: "GET" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/knowledge/documents/doc_1",
      expect.objectContaining({ method: "GET" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/knowledge/stats?collection=ops_docs",
      expect.objectContaining({ method: "GET" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      "/api/v1/knowledge/collections?collection=ops_docs",
      expect.objectContaining({ method: "GET" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      5,
      "/api/v1/knowledge/jobs/job_1",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("uploads FormData without JSON Content-Type and ingests text with CSRF token", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            duplicate: false,
            status: "QUEUED",
            job_id: "job_upload_1",
            document: { document_id: "doc_up_1" },
          }),
          { status: 202 },
        ),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const file = new File(["# Runbook"], "runbook.md", { type: "text/markdown" });
    await uploadKnowledgeDocument({
      file,
      collection: "ops_docs",
      display_name: "Runbook",
      on_duplicate: "skip",
      run_async: true,
    });

    const uploadCall = fetchMock.mock.calls[0] as [string, RequestInit];
    const uploadHeaders = uploadCall[1].headers as Headers;
    expect(uploadCall[0]).toBe("/api/v1/knowledge/documents/upload");
    expect(uploadCall[1].body).toBeInstanceOf(FormData);
    expect(uploadHeaders.get("Content-Type")).toBeNull();
    expect(uploadHeaders.get("X-CSRF-Token")).toBe("csrf-knowledge-123");

    await ingestKnowledgeText({
      filename: "notes.md",
      content: "kubectl get pods",
      file_format: "markdown",
      collection: "ops_docs",
    });
    const textCall = fetchMock.mock.calls[1] as [string, RequestInit];
    const textHeaders = textCall[1].headers as Headers;
    expect(textCall[0]).toBe("/api/v1/knowledge/documents/text");
    expect(textHeaders.get("Content-Type")).toBe("application/json");
    expect(textHeaders.get("X-CSRF-Token")).toBe("csrf-knowledge-123");
  });

  it("executes search, grounded query, and delete with expected_version", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 })),
    );
    vi.stubGlobal("fetch", fetchMock);

    await searchKnowledge({ query: "CrashLoopBackOff", collection: "ops_docs", top_k: 4 });
    await queryKnowledge({ question: "How do I debug pods?", collection: "ops_docs", top_k: 3 });
    await deleteKnowledgeDocument("doc_9", 2);

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/knowledge/search",
      expect.objectContaining({ method: "POST" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/knowledge/query",
      expect.objectContaining({ method: "POST" }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/knowledge/documents/doc_9?expected_version=2",
      expect.objectContaining({ method: "DELETE" }),
    );
  });

  it("rejects invalid document or job identifiers before making network calls", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(getKnowledgeDocument("../etc/passwd")).rejects.toMatchObject({
      code: "VALIDATION_ERROR",
    });
    await expect(getKnowledgeJobStatus("bad id!")).rejects.toMatchObject({
      code: "VALIDATION_ERROR",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
