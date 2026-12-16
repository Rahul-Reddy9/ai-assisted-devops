import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/AuthProvider";
import { AppRoutes } from "../routes/router";
import type { KnowledgeDocumentItem } from "../types/api";

function makeDoc(overrides: Partial<KnowledgeDocumentItem> = {}): KnowledgeDocumentItem {
  return {
    document_id: "doc_k8s_1",
    collection: "devops_ai_rag",
    safe_filename: "pod_runbook.md",
    display_name: "Pod CrashLoop Runbook",
    source_type: "text",
    file_format: "markdown",
    content_hash: "abc123",
    file_size_bytes: 512,
    character_count: 500,
    chunk_count: 3,
    status: "READY",
    version: 1,
    metadata: { team: "sre" },
    error_summary: null,
    job_id: "job_ing_1",
    created_by: "admin",
    updated_by: "admin",
    created_at: "2026-12-16T00:00:00+00:00",
    updated_at: "2026-12-16T00:00:00+00:00",
    indexed_at: "2026-12-16T00:00:05+00:00",
    ...overrides,
  };
}

function renderKnowledgeRoute() {
  return render(
    <MemoryRouter initialEntries={["/knowledge"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("KnowledgePage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders read-only mode for viewers without knowledge:write or knowledge:delete", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: string) => {
        if (input === "/api/v1/auth/me") {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                user: {
                  id: "u-viewer",
                  username: "viewer1",
                  role: "viewer",
                  permissions: ["health:read", "knowledge:read"],
                  is_active: true,
                },
                csrf_token: "csrf-v",
                expires_at: "2026-12-17T00:00:00+00:00",
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/knowledge/stats")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                collection: null,
                active_documents: 1,
                total_chunks: 3,
                vector_store_chunks: 3,
                total_bytes: 512,
                collection_count: 1,
                by_status: { READY: 1 },
                embedding_provider: "mock",
                embedding_model: "mock-embed",
                embedding_dimension: 64,
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/knowledge/documents")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ items: [makeDoc()], total: 1, limit: 50, offset: 0 }),
              { status: 200 },
            ),
          );
        }
        return Promise.resolve(new Response("Not found", { status: 404 }));
      }),
    );

    renderKnowledgeRoute();

    await waitFor(() => {
      expect(screen.getByText("Pod CrashLoop Runbook")).toBeInTheDocument();
    });
    expect(screen.getByRole("heading", { name: "Knowledge" })).toBeInTheDocument();
    expect(screen.getByText("Read-only access")).toBeInTheDocument();
    expect(screen.getByText(/Document upload and text ingestion require/i)).toBeInTheDocument();
  });

  it(
    "supports text ingestion, job status, search, grounded Q&A with citations, abstention, errors, and document deletion",
    async () => {
      const user = userEvent.setup({ delay: null });
    const doc = makeDoc();
    let docsList = [doc];
    let queryCall = 0;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: {
                id: "u-admin",
                username: "rootadmin",
                role: "admin",
                permissions: [
                  "knowledge:read",
                  "knowledge:write",
                  "knowledge:delete",
                  "knowledge:admin",
                ],
                is_active: true,
              },
              csrf_token: "csrf-admin",
              expires_at: "2026-12-17T00:00:00+00:00",
            }),
            { status: 200 },
          ),
        );
      }
      if (input.startsWith("/api/v1/knowledge/stats")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              collection: null,
              active_documents: docsList.length,
              total_chunks: docsList.length * 3,
              vector_store_chunks: docsList.length * 3,
              total_bytes: 512,
              collection_count: 1,
              by_status: { READY: docsList.length },
              embedding_provider: "mock",
              embedding_model: "mock-embed",
              embedding_dimension: 64,
            }),
            { status: 200 },
          ),
        );
      }
      if (
        input.startsWith("/api/v1/knowledge/documents/doc_k8s_1") &&
        init?.method === "DELETE"
      ) {
        docsList = [];
        return Promise.resolve(
          new Response(
            JSON.stringify({
              document_id: "doc_k8s_1",
              collection: "devops_ai_rag",
              deleted_chunks: 3,
              already_deleted: false,
              hard_deleted: false,
              status: "DELETED",
            }),
            { status: 200 },
          ),
        );
      }
      if (input === "/api/v1/knowledge/documents/doc_k8s_1") {
        return Promise.resolve(new Response(JSON.stringify(doc), { status: 200 }));
      }
      if (input.startsWith("/api/v1/knowledge/documents?")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ items: docsList, total: docsList.length, limit: 50, offset: 0 }),
            { status: 200 },
          ),
        );
      }
      if (input === "/api/v1/knowledge/documents/text" && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              duplicate: false,
              status: "QUEUED",
              job_id: "job_text_1",
              document: doc,
            }),
            { status: 202 },
          ),
        );
      }
      if (input === "/api/v1/knowledge/jobs/job_text_1") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "job_text_1",
              job_type: "knowledge.text",
              status: "succeeded",
              cancel_requested: false,
              timeout_seconds: 120,
              queue_deadline_at: null,
              created_at: "2026-12-16T00:00:00+00:00",
              started_at: "2026-12-16T00:00:01+00:00",
              finished_at: "2026-12-16T00:00:02+00:00",
              error_message: null,
              result_summary: null,
              created_by: "u-admin",
            }),
            { status: 200 },
          ),
        );
      }
      if (input === "/api/v1/knowledge/query" && init?.method === "POST") {
        queryCall += 1;
        if (queryCall === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                collection: "devops_ai_rag",
                top_k: 5,
                score_threshold: 0.0,
                answer: "Run kubectl describe pod to inspect CrashLoopBackOff [doc_k8s_1].",
                abstained: false,
                abstention_reason: null,
                citations: [
                  {
                    document_id: "doc_k8s_1",
                    chunk_id: "chunk_1",
                    source_name: "Pod CrashLoop Runbook",
                    similarity_score: 0.912,
                    chunk_index: 0,
                    total_chunks: 3,
                    metadata: { collection: "devops_ai_rag" },
                  },
                ],
                rejected_citations: [],
                retrieved_chunks: 1,
                included_chunks: 1,
                provider: "ollama",
                model: "llama3.2",
                fallback_used: false,
              }),
              { status: 200 },
            ),
          );
        }
        if (queryCall === 2) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                collection: "devops_ai_rag",
                top_k: 5,
                score_threshold: 0.0,
                answer: "Insufficient evidence in the knowledge base to answer this question.",
                abstained: true,
                abstention_reason: "no_relevant_sources",
                citations: [],
                rejected_citations: [],
                retrieved_chunks: 0,
                included_chunks: 0,
                provider: null,
                model: null,
                fallback_used: false,
              }),
              { status: 200 },
            ),
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "LLM_PROVIDER_ERROR",
                message: "Provider 'ollama' error: upstream timeout",
                request_id: "req-qa-502",
              },
            }),
            { status: 502 },
          ),
        );
      }
      if (input === "/api/v1/knowledge/search" && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              collection: "devops_ai_rag",
              top_k: 5,
              score_threshold: 0.0,
              total_hits: 1,
              hits: [
                {
                  chunk_id: "chunk_1",
                  document_id: "doc_k8s_1",
                  collection: "devops_ai_rag",
                  safe_filename: "pod_runbook.md",
                  display_name: "Pod CrashLoop Runbook",
                  chunk_index: 0,
                  total_chunks: 3,
                  similarity_score: 0.875,
                  content: "Inspect CrashLoopBackOff using kubectl describe pod.",
                  metadata: { team: "sre" },
                },
              ],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderKnowledgeRoute();

    await waitFor(() => {
      expect(screen.getByText("Pod CrashLoop Runbook")).toBeInTheDocument();
    });

    // 1. Grounded Q&A with verified citation + click View Document
    await user.type(
      screen.getByLabelText("Question"),
      "How do I inspect CrashLoopBackOff events?",
    );
    await user.click(screen.getByRole("button", { name: "Ask Knowledge Base" }));

    await waitFor(() => {
      expect(
        screen.getByText(/Run kubectl describe pod to inspect CrashLoopBackOff/i),
      ).toBeInTheDocument();
    });
    expect(screen.getByText("Verified Citations (1)")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /View Document/i }));
    await waitFor(() => {
      expect(screen.getByText("doc_k8s_1")).toBeInTheDocument();
    });

    // 2. Abstention display
    await user.click(screen.getByRole("button", { name: "Ask Knowledge Base" }));
    await waitFor(() => {
      expect(screen.getByText(/Abstained — Insufficient Grounded Evidence/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/Reason: no_relevant_sources/i)).toBeInTheDocument();

    // 3. Provider 502 error display
    await user.click(screen.getByRole("button", { name: "Ask Knowledge Base" }));
    await waitFor(() => {
      expect(screen.getByText("Knowledge Q&A failed")).toBeInTheDocument();
    });
    expect(screen.getByText(/Provider 'ollama' error: upstream timeout/i)).toBeInTheDocument();

    // 4. Semantic search mode
    await user.click(screen.getByRole("tab", { name: "Semantic Search" }));
    await user.type(screen.getByLabelText("Semantic search query"), "CrashLoopBackOff");
    await user.click(screen.getByRole("button", { name: "Search Knowledge" }));
    await waitFor(() => {
      expect(
        screen.getByText("Inspect CrashLoopBackOff using kubectl describe pod."),
      ).toBeInTheDocument();
    });
    expect(screen.getByText("Score 0.875")).toBeInTheDocument();

    // 5. Text ingestion + job status
    await user.type(screen.getByLabelText("Content"), "New SRE runbook content.");
    await user.click(screen.getByRole("button", { name: "Ingest Text" }));
    await waitFor(() => {
      expect(screen.getByText("job_text_1")).toBeInTheDocument();
    });
    expect(screen.getByText("succeeded")).toBeInTheDocument();

    // 6. Delete document with confirmation
    await user.click(screen.getByRole("button", { name: "Delete Document" }));
    await user.click(screen.getByRole("button", { name: "Confirm Delete" }));
    await waitFor(() => {
      expect(screen.getByText("No knowledge documents found")).toBeInTheDocument();
    });
  },
    15_000,
  );
});
