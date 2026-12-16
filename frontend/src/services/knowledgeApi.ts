import type {
  JobResponse,
  KnowledgeCollectionsResponse,
  KnowledgeDeleteResponse,
  KnowledgeDocumentItem,
  KnowledgeDocumentListResponse,
  KnowledgeDocumentStatus,
  KnowledgeFileFormat,
  KnowledgeIngestionResponse,
  KnowledgeQueryRequest,
  KnowledgeQueryResponse,
  KnowledgeSearchRequest,
  KnowledgeSearchResponse,
  KnowledgeStatsResponse,
  KnowledgeTextIngestRequest,
  KnowledgeUploadIngestInput,
} from "../types/api";
import { ApiClientError } from "../utils/errors";
import { apiRequest } from "./apiClient";

export const DEFAULT_KNOWLEDGE_COLLECTION = "devops_ai_rag";
const KNOWLEDGE_ID_REGEX = /^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$/;

export interface ListKnowledgeDocumentsParams {
  collection?: string;
  status?: Exclude<KnowledgeDocumentStatus, "DELETED"> | "";
  file_format?: KnowledgeFileFormat | "";
  q?: string;
  sort_by?: "updated_at" | "created_at" | "safe_filename" | "chunk_count" | "status";
  sort_order?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

function assertValidKnowledgeId(id: string, label: string): string {
  const trimmed = id.trim();
  if (!KNOWLEDGE_ID_REGEX.test(trimmed)) {
    throw new ApiClientError({
      status: 422,
      code: "VALIDATION_ERROR",
      message: `Invalid ${label} format.`,
    });
  }
  return trimmed;
}

export async function listKnowledgeDocuments(
  params: ListKnowledgeDocumentsParams = {},
  signal?: AbortSignal,
): Promise<KnowledgeDocumentListResponse> {
  const query = new URLSearchParams();
  if (params.collection && params.collection.trim().length > 0) {
    query.set("collection", params.collection.trim());
  }
  if (params.status) {
    query.set("status", params.status);
  }
  if (params.file_format) {
    query.set("file_format", params.file_format);
  }
  if (params.q && params.q.trim().length > 0) {
    query.set("q", params.q.trim());
  }
  if (params.sort_by) {
    query.set("sort_by", params.sort_by);
  }
  if (params.sort_order) {
    query.set("sort_order", params.sort_order);
  }
  if (params.limit !== undefined) {
    query.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    query.set("offset", String(params.offset));
  }
  const qs = query.toString();
  return apiRequest<KnowledgeDocumentListResponse>(
    qs ? `/knowledge/documents?${qs}` : "/knowledge/documents",
    { signal },
  );
}

export async function getKnowledgeDocument(
  documentId: string,
  signal?: AbortSignal,
): Promise<KnowledgeDocumentItem> {
  const safeId = assertValidKnowledgeId(documentId, "document_id");
  return apiRequest<KnowledgeDocumentItem>(`/knowledge/documents/${encodeURIComponent(safeId)}`, {
    signal,
  });
}

export async function uploadKnowledgeDocument(
  input: KnowledgeUploadIngestInput,
  signal?: AbortSignal,
): Promise<KnowledgeIngestionResponse> {
  const formData = new FormData();
  formData.append("file", input.file);
  if (input.collection && input.collection.trim().length > 0) {
    formData.append("collection", input.collection.trim());
  }
  if (input.display_name && input.display_name.trim().length > 0) {
    formData.append("display_name", input.display_name.trim());
  }
  if (input.metadata && Object.keys(input.metadata).length > 0) {
    formData.append("metadata_json", JSON.stringify(input.metadata));
  }
  if (input.on_duplicate) {
    formData.append("on_duplicate", input.on_duplicate);
  }
  if (input.run_async !== undefined) {
    formData.append("run_async", String(input.run_async));
  }
  return apiRequest<KnowledgeIngestionResponse>("/knowledge/documents/upload", {
    method: "POST",
    body: formData,
    signal,
  });
}

export async function ingestKnowledgeText(
  payload: KnowledgeTextIngestRequest,
  signal?: AbortSignal,
): Promise<KnowledgeIngestionResponse> {
  return apiRequest<KnowledgeIngestionResponse>("/knowledge/documents/text", {
    method: "POST",
    body: payload,
    signal,
  });
}

export async function deleteKnowledgeDocument(
  documentId: string,
  expectedVersion?: number,
  signal?: AbortSignal,
): Promise<KnowledgeDeleteResponse> {
  const safeId = assertValidKnowledgeId(documentId, "document_id");
  const suffix =
    expectedVersion !== undefined
      ? `?expected_version=${encodeURIComponent(String(expectedVersion))}`
      : "";
  return apiRequest<KnowledgeDeleteResponse>(
    `/knowledge/documents/${encodeURIComponent(safeId)}${suffix}`,
    {
      method: "DELETE",
      signal,
    },
  );
}

export async function searchKnowledge(
  payload: KnowledgeSearchRequest,
  signal?: AbortSignal,
): Promise<KnowledgeSearchResponse> {
  return apiRequest<KnowledgeSearchResponse>("/knowledge/search", {
    method: "POST",
    body: payload,
    signal,
  });
}

export async function queryKnowledge(
  payload: KnowledgeQueryRequest,
  signal?: AbortSignal,
): Promise<KnowledgeQueryResponse> {
  return apiRequest<KnowledgeQueryResponse>("/knowledge/query", {
    method: "POST",
    body: payload,
    signal,
  });
}

export async function listKnowledgeCollections(
  collection?: string,
  signal?: AbortSignal,
): Promise<KnowledgeCollectionsResponse> {
  const qs =
    collection && collection.trim().length > 0
      ? `?collection=${encodeURIComponent(collection.trim())}`
      : "";
  return apiRequest<KnowledgeCollectionsResponse>(`/knowledge/collections${qs}`, { signal });
}

export async function getKnowledgeStats(
  collection?: string,
  signal?: AbortSignal,
): Promise<KnowledgeStatsResponse> {
  const qs =
    collection && collection.trim().length > 0
      ? `?collection=${encodeURIComponent(collection.trim())}`
      : "";
  return apiRequest<KnowledgeStatsResponse>(`/knowledge/stats${qs}`, { signal });
}

export async function getKnowledgeJobStatus(
  jobId: string,
  signal?: AbortSignal,
): Promise<JobResponse> {
  const safeId = assertValidKnowledgeId(jobId, "job_id");
  return apiRequest<JobResponse>(`/knowledge/jobs/${encodeURIComponent(safeId)}`, { signal });
}
