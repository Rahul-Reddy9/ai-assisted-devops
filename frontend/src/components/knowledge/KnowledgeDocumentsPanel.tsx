import { Eye, Search, Trash2 } from "lucide-react";
import { useState } from "react";
import type { KnowledgeDocumentItem, KnowledgeDocumentStatus } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { formatTimestamp } from "../../utils/formatters";
import { Badge, type BadgeVariant } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

function docStatusVariant(status: KnowledgeDocumentStatus): BadgeVariant {
  switch (status) {
    case "READY":
      return "success";
    case "FAILED":
    case "DELETED":
      return "danger";
    case "PROCESSING":
      return "accent";
    case "PENDING":
    default:
      return "warning";
  }
}

export function KnowledgeDocumentsPanel({
  documents,
  total,
  loading,
  error,
  collectionFilter,
  statusFilter,
  searchQuery,
  onCollectionFilterChange,
  onStatusFilterChange,
  onSearchQueryChange,
  selectedDocument,
  detailLoading,
  detailError,
  onSelectDocument,
  canDelete,
  onDeleteDocument,
}: {
  documents: KnowledgeDocumentItem[];
  total: number;
  loading: boolean;
  error: unknown;
  collectionFilter: string;
  statusFilter: Exclude<KnowledgeDocumentStatus, "DELETED"> | "";
  searchQuery: string;
  onCollectionFilterChange: (value: string) => void;
  onStatusFilterChange: (value: Exclude<KnowledgeDocumentStatus, "DELETED"> | "") => void;
  onSearchQueryChange: (value: string) => void;
  selectedDocument: KnowledgeDocumentItem | null;
  detailLoading: boolean;
  detailError: unknown;
  onSelectDocument: (documentId: string) => void;
  canDelete: boolean;
  onDeleteDocument: (doc: KnowledgeDocumentItem) => Promise<void>;
}) {
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<unknown>(null);

  const handleConfirmDelete = async (doc: KnowledgeDocumentItem) => {
    setDeleteError(null);
    setDeleting(true);
    try {
      await onDeleteDocument(doc);
      setConfirmingDeleteId(null);
    } catch (err) {
      setDeleteError(err);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="grid gap-6 lg:grid-cols-12">
      <Card className="p-5 lg:col-span-7">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-slate-100">Knowledge Documents</h2>
            <p className="text-xs text-slate-400">
              {total} active {total === 1 ? "document" : "documents"} in catalog
            </p>
          </div>
        </div>

        <div className="mb-4 grid gap-3 sm:grid-cols-3">
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Search</span>
            <div className="relative">
              <Search
                className="pointer-events-none absolute top-2.5 left-2.5 h-3.5 w-3.5 text-slate-500"
                aria-hidden="true"
              />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => onSearchQueryChange(e.target.value)}
                placeholder="Filename or ID..."
                className="w-full rounded-md border border-slate-700 bg-slate-950 py-2 pr-3 pl-8 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Collection</span>
            <input
              type="text"
              value={collectionFilter}
              onChange={(e) => onCollectionFilterChange(e.target.value)}
              placeholder="All collections"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-slate-300">Status</span>
            <select
              value={statusFilter}
              onChange={(e) =>
                onStatusFilterChange(
                  e.target.value as Exclude<KnowledgeDocumentStatus, "DELETED"> | "",
                )
              }
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              <option value="">All statuses</option>
              <option value="READY">READY</option>
              <option value="PROCESSING">PROCESSING</option>
              <option value="PENDING">PENDING</option>
              <option value="FAILED">FAILED</option>
            </select>
          </label>
        </div>

        {error ? (
          <ErrorAlert {...formatApiErrorMessage(error)} title="Failed to load documents" />
        ) : loading ? (
          <div className="space-y-2">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
          </div>
        ) : documents.length === 0 ? (
          <EmptyState
            title="No knowledge documents found"
            description="Ingest a document above or clear active filters to view indexed documents."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-slate-800 text-xs text-slate-400">
                  <th className="py-2 pr-3 font-medium">Document</th>
                  <th className="py-2 pr-3 font-medium">Collection</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 pr-3 font-medium">Chunks</th>
                  <th className="py-2 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {documents.map((doc) => {
                  const isSelected = selectedDocument?.document_id === doc.document_id;
                  return (
                    <tr
                      key={doc.document_id}
                      className={isSelected ? "bg-indigo-500/10" : "hover:bg-slate-800/40"}
                    >
                      <td className="py-2.5 pr-3">
                        <div className="font-medium text-slate-100">{doc.display_name}</div>
                        <div className="font-mono text-xs text-slate-400">{doc.safe_filename}</div>
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-xs text-slate-300">
                        {doc.collection}
                      </td>
                      <td className="py-2.5 pr-3">
                        <Badge variant={docStatusVariant(doc.status)}>{doc.status}</Badge>
                      </td>
                      <td className="py-2.5 pr-3 text-xs text-slate-300">{doc.chunk_count}</td>
                      <td className="py-2.5 text-right">
                        <Button
                          variant="ghost"
                          onClick={() => {
                            setConfirmingDeleteId(null);
                            setDeleteError(null);
                            onSelectDocument(doc.document_id);
                          }}
                          aria-label={`Inspect ${doc.display_name}`}
                        >
                          <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>Inspect</span>
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card className="p-5 lg:col-span-5">
        <h2 className="mb-3 text-base font-semibold text-slate-100">Document Details</h2>

        {detailError ? (
          <ErrorAlert
            {...formatApiErrorMessage(detailError)}
            title="Failed to load document details"
          />
        ) : detailLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-6 w-2/3" />
            <Skeleton className="h-24 w-full" />
          </div>
        ) : !selectedDocument ? (
          <EmptyState
            title="No document selected"
            description="Select a document from the catalog or click a citation in Q&A to inspect its metadata."
          />
        ) : (
          <div className="space-y-4">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  {selectedDocument.display_name}
                </h3>
                <p className="font-mono text-xs text-slate-400">
                  {selectedDocument.document_id}
                </p>
              </div>
              <Badge variant={docStatusVariant(selectedDocument.status)}>
                {selectedDocument.status}
              </Badge>
            </div>

            <dl className="grid grid-cols-2 gap-x-4 gap-y-2 rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs">
              <div>
                <dt className="text-slate-400">Collection</dt>
                <dd className="font-mono text-slate-200">{selectedDocument.collection}</dd>
              </div>
              <div>
                <dt className="text-slate-400">Filename</dt>
                <dd className="font-mono text-slate-200">{selectedDocument.safe_filename}</dd>
              </div>
              <div>
                <dt className="text-slate-400">Format / Source</dt>
                <dd className="text-slate-200">
                  {selectedDocument.file_format} ({selectedDocument.source_type})
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Chunks / Version</dt>
                <dd className="text-slate-200">
                  {selectedDocument.chunk_count} chunks · v{selectedDocument.version}
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Size</dt>
                <dd className="text-slate-200">
                  {selectedDocument.file_size_bytes} B ({selectedDocument.character_count} chars)
                </dd>
              </div>
              <div>
                <dt className="text-slate-400">Updated</dt>
                <dd className="text-slate-200">{formatTimestamp(selectedDocument.updated_at)}</dd>
              </div>
            </dl>

            {selectedDocument.error_summary ? (
              <ErrorAlert title="Indexing error" message={selectedDocument.error_summary} />
            ) : null}

            {Object.keys(selectedDocument.metadata).length > 0 ? (
              <div className="space-y-1">
                <p className="text-xs font-medium text-slate-300">Metadata</p>
                <pre className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-2.5 font-mono text-xs text-slate-300">
                  {JSON.stringify(selectedDocument.metadata, null, 2)}
                </pre>
              </div>
            ) : null}

            {deleteError ? (
              <ErrorAlert {...formatApiErrorMessage(deleteError)} title="Delete failed" />
            ) : null}

            {canDelete ? (
              <div className="border-t border-slate-800 pt-3">
                {confirmingDeleteId === selectedDocument.document_id ? (
                  <div className="space-y-2 rounded-md border border-rose-500/40 bg-rose-950/30 p-3">
                    <p className="text-xs text-rose-100">
                      Delete <strong>{selectedDocument.display_name}</strong> and purge its{" "}
                      {selectedDocument.chunk_count} vector chunks?
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <Button
                        variant="danger"
                        isLoading={deleting}
                        onClick={() => void handleConfirmDelete(selectedDocument)}
                      >
                        Confirm Delete
                      </Button>
                      <Button
                        variant="secondary"
                        disabled={deleting}
                        onClick={() => setConfirmingDeleteId(null)}
                      >
                        Cancel
                      </Button>
                    </div>
                  </div>
                ) : (
                  <Button
                    variant="danger"
                    onClick={() => {
                      setDeleteError(null);
                      setConfirmingDeleteId(selectedDocument.document_id);
                    }}
                  >
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                    <span>Delete Document</span>
                  </Button>
                )}
              </div>
            ) : null}
          </div>
        )}
      </Card>
    </div>
  );
}
