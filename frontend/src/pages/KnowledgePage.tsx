import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { KnowledgeDocumentsPanel } from "../components/knowledge/KnowledgeDocumentsPanel";
import { KnowledgeIngestionPanel } from "../components/knowledge/KnowledgeIngestionPanel";
import { KnowledgeSearchAndQaPanel } from "../components/knowledge/KnowledgeSearchAndQaPanel";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { ErrorAlert } from "../components/ui/ErrorAlert";
import { PageHeader } from "../components/ui/PageHeader";
import { Skeleton } from "../components/ui/Skeleton";
import { useAuth } from "../hooks/useAuth";
import {
  deleteKnowledgeDocument,
  getKnowledgeDocument,
  getKnowledgeStats,
  listKnowledgeDocuments,
} from "../services/knowledgeApi";
import type {
  KnowledgeDocumentItem,
  KnowledgeDocumentStatus,
  KnowledgeStatsResponse,
} from "../types/api";
import { formatApiErrorMessage } from "../utils/errors";
import { hasPermission } from "../utils/permissions";

export function KnowledgePage() {
  const { session } = useAuth();
  const user = session?.user ?? null;
  const canRead = hasPermission(user, "knowledge:read");
  const canWrite = hasPermission(user, "knowledge:write");
  const canDelete = hasPermission(user, "knowledge:delete");

  const [collectionFilter, setCollectionFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<Exclude<KnowledgeDocumentStatus, "DELETED"> | "">(
    "",
  );
  const [searchQuery, setSearchQuery] = useState("");

  const [stats, setStats] = useState<KnowledgeStatsResponse | null>(null);
  const [statsLoading, setStatsLoading] = useState(true);
  const [statsError, setStatsError] = useState<unknown>(null);

  const [documents, setDocuments] = useState<KnowledgeDocumentItem[]>([]);
  const [totalDocuments, setTotalDocuments] = useState(0);
  const [docsLoading, setDocsLoading] = useState(true);
  const [docsError, setDocsError] = useState<unknown>(null);

  const [selectedDocument, setSelectedDocument] = useState<KnowledgeDocumentItem | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<unknown>(null);

  const refreshSeq = useRef(0);

  const loadKnowledgeData = useCallback(async () => {
    if (!canRead) {
      setStatsLoading(false);
      setDocsLoading(false);
      return;
    }

    const seq = ++refreshSeq.current;
    setStatsLoading(true);
    setDocsLoading(true);
    setStatsError(null);
    setDocsError(null);

    const trimmedCollection = collectionFilter.trim() || undefined;
    const trimmedSearch = searchQuery.trim() || undefined;

    const [statsRes, docsRes] = await Promise.allSettled([
      getKnowledgeStats(trimmedCollection),
      listKnowledgeDocuments({
        collection: trimmedCollection,
        status: statusFilter || undefined,
        q: trimmedSearch,
        limit: 50,
        offset: 0,
      }),
    ]);

    if (seq !== refreshSeq.current) {
      return;
    }

    if (statsRes.status === "fulfilled") {
      setStats(statsRes.value);
    } else {
      setStatsError(statsRes.reason);
    }
    setStatsLoading(false);

    if (docsRes.status === "fulfilled") {
      setDocuments(docsRes.value.items);
      setTotalDocuments(docsRes.value.total);
    } else {
      setDocsError(docsRes.reason);
    }
    setDocsLoading(false);
  }, [canRead, collectionFilter, searchQuery, statusFilter]);

  useEffect(() => {
    void loadKnowledgeData();
  }, [loadKnowledgeData]);

  const handleSelectDocument = useCallback(async (documentId: string) => {
    setDetailError(null);
    setDetailLoading(true);
    try {
      const doc = await getKnowledgeDocument(documentId);
      setSelectedDocument(doc);
    } catch (err) {
      setDetailError(err);
    } finally {
      setDetailLoading(false);
    }
  }, []);

  const handleDeleteDocument = useCallback(
    async (doc: KnowledgeDocumentItem) => {
      await deleteKnowledgeDocument(doc.document_id, doc.version);
      if (selectedDocument?.document_id === doc.document_id) {
        setSelectedDocument(null);
      }
      await loadKnowledgeData();
    },
    [loadKnowledgeData, selectedDocument],
  );

  if (!canRead) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Knowledge"
          description="Grounded RAG knowledge base, document ingestion, and semantic search."
        />
        <ErrorAlert
          title="Insufficient permissions"
          message="Your account does not include the knowledge:read permission required to access the Knowledge base."
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Knowledge"
        description="Ingest operational runbooks, run semantic search, and ask grounded questions with verified citations."
        badge={!canWrite ? <Badge variant="neutral">Read-only access</Badge> : undefined}
        actions={
          <Button
            variant="secondary"
            disabled={docsLoading || statsLoading}
            onClick={() => void loadKnowledgeData()}
          >
            <RefreshCw
              className={docsLoading || statsLoading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
              aria-hidden="true"
            />
            <span>Refresh</span>
          </Button>
        }
      />

      {statsError ? (
        <ErrorAlert
          {...formatApiErrorMessage(statsError)}
          title="Failed to load knowledge statistics"
        />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Card className="p-4">
            <p className="text-xs text-slate-400">Active Documents</p>
            {statsLoading || !stats ? (
              <Skeleton className="mt-2 h-7 w-16" />
            ) : (
              <p className="mt-1 text-2xl font-semibold text-slate-100">{stats.active_documents}</p>
            )}
          </Card>
          <Card className="p-4">
            <p className="text-xs text-slate-400">Indexed Chunks (Catalog / Vector)</p>
            {statsLoading || !stats ? (
              <Skeleton className="mt-2 h-7 w-24" />
            ) : (
              <p className="mt-1 text-2xl font-semibold text-slate-100">
                {stats.total_chunks} / {stats.vector_store_chunks}
              </p>
            )}
          </Card>
          <Card className="p-4">
            <p className="text-xs text-slate-400">Collections</p>
            {statsLoading || !stats ? (
              <Skeleton className="mt-2 h-7 w-16" />
            ) : (
              <p className="mt-1 text-2xl font-semibold text-slate-100">{stats.collection_count}</p>
            )}
          </Card>
          <Card className="p-4">
            <p className="text-xs text-slate-400">Embedding Model</p>
            {statsLoading || !stats ? (
              <Skeleton className="mt-2 h-7 w-32" />
            ) : (
              <p className="mt-1 truncate font-mono text-sm font-semibold text-slate-100">
                {stats.embedding_provider} / {stats.embedding_model} ({stats.embedding_dimension}d)
              </p>
            )}
          </Card>
        </div>
      )}

      <KnowledgeSearchAndQaPanel
        onInspectDocument={(docId) => void handleSelectDocument(docId)}
      />

      <KnowledgeIngestionPanel
        canWrite={canWrite}
        onIngestionComplete={() => void loadKnowledgeData()}
      />

      <KnowledgeDocumentsPanel
        documents={documents}
        total={totalDocuments}
        loading={docsLoading}
        error={docsError}
        collectionFilter={collectionFilter}
        statusFilter={statusFilter}
        searchQuery={searchQuery}
        onCollectionFilterChange={setCollectionFilter}
        onStatusFilterChange={setStatusFilter}
        onSearchQueryChange={setSearchQuery}
        selectedDocument={selectedDocument}
        detailLoading={detailLoading}
        detailError={detailError}
        onSelectDocument={(docId) => void handleSelectDocument(docId)}
        canDelete={canDelete}
        onDeleteDocument={handleDeleteDocument}
      />
    </div>
  );
}
