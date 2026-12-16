import { AlertTriangle, BookOpen, ExternalLink, Loader2, MessageSquare, Search } from "lucide-react";
import { type FormEvent, useState } from "react";
import {
  DEFAULT_KNOWLEDGE_COLLECTION,
  queryKnowledge,
  searchKnowledge,
} from "../../services/knowledgeApi";
import type { KnowledgeQueryResponse, KnowledgeSearchResponse } from "../../types/api";
import { formatApiErrorMessage } from "../../utils/errors";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";

type QueryMode = "qa" | "search";

export function KnowledgeSearchAndQaPanel({
  defaultCollection = DEFAULT_KNOWLEDGE_COLLECTION,
  onInspectDocument,
}: {
  defaultCollection?: string;
  onInspectDocument: (documentId: string) => void;
}) {
  const [mode, setMode] = useState<QueryMode>("qa");
  const [collection, setCollection] = useState(defaultCollection);
  const [topK, setTopK] = useState("5");
  const [scoreThreshold, setScoreThreshold] = useState("");

  // Q&A state
  const [question, setQuestion] = useState("");
  const [qaLoading, setQaLoading] = useState(false);
  const [qaError, setQaError] = useState<unknown>(null);
  const [qaResult, setQaResult] = useState<KnowledgeQueryResponse | null>(null);

  // Search state
  const [searchQuery, setSearchQuery] = useState("");
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<unknown>(null);
  const [searchResult, setSearchResult] = useState<KnowledgeSearchResponse | null>(null);

  const parseOptionalBounds = (): { top_k?: number; score_threshold?: number } | null => {
    const parsedTopK = topK.trim() ? Number.parseInt(topK.trim(), 10) : undefined;
    if (
      parsedTopK !== undefined &&
      (!Number.isFinite(parsedTopK) || parsedTopK < 1 || parsedTopK > 50)
    ) {
      return null;
    }
    const parsedThresh = scoreThreshold.trim()
      ? Number.parseFloat(scoreThreshold.trim())
      : undefined;
    if (
      parsedThresh !== undefined &&
      (!Number.isFinite(parsedThresh) || parsedThresh < 0 || parsedThresh > 1)
    ) {
      return null;
    }
    return { top_k: parsedTopK, score_threshold: parsedThresh };
  };

  const handleQaSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (qaLoading) {
      return;
    }
    setQaError(null);

    const trimmed = question.trim();
    if (!trimmed) {
      setQaError(new Error("Enter a question to ask the knowledge base."));
      return;
    }
    const bounds = parseOptionalBounds();
    if (!bounds) {
      setQaError(new Error("top_k must be 1–50 and score_threshold must be 0.0–1.0."));
      return;
    }

    setQaLoading(true);
    try {
      const response = await queryKnowledge({
        question: trimmed,
        collection: collection.trim() || DEFAULT_KNOWLEDGE_COLLECTION,
        top_k: bounds.top_k,
        score_threshold: bounds.score_threshold,
      });
      setQaResult(response);
    } catch (err) {
      setQaError(err);
    } finally {
      setQaLoading(false);
    }
  };

  const handleSearchSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (searchLoading) {
      return;
    }
    setSearchError(null);

    const trimmed = searchQuery.trim();
    if (!trimmed) {
      setSearchError(new Error("Enter a semantic search query."));
      return;
    }
    const bounds = parseOptionalBounds();
    if (!bounds) {
      setSearchError(new Error("top_k must be 1–50 and score_threshold must be 0.0–1.0."));
      return;
    }

    setSearchLoading(true);
    try {
      const response = await searchKnowledge({
        query: trimmed,
        collection: collection.trim() || DEFAULT_KNOWLEDGE_COLLECTION,
        top_k: bounds.top_k,
        score_threshold: bounds.score_threshold,
      });
      setSearchResult(response);
    } catch (err) {
      setSearchError(err);
    } finally {
      setSearchLoading(false);
    }
  };

  return (
    <Card className="p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Grounded Q&A & Semantic Search</h2>
          <p className="text-xs text-slate-400">
            Ask questions with verified source citations or inspect raw semantic chunk matches.
          </p>
        </div>
        <div role="tablist" aria-label="Knowledge query mode" className="flex gap-1 rounded-md bg-slate-950/70 p-1">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "qa"}
            onClick={() => setMode("qa")}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              mode === "qa"
                ? "bg-indigo-600 text-white"
                : "text-slate-300 hover:bg-slate-800 hover:text-slate-100"
            }`}
          >
            <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Grounded Q&A</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "search"}
            onClick={() => setMode("search")}
            className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              mode === "search"
                ? "bg-indigo-600 text-white"
                : "text-slate-300 hover:bg-slate-800 hover:text-slate-100"
            }`}
          >
            <Search className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Semantic Search</span>
          </button>
        </div>
      </div>

      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Collection</span>
          <input
            type="text"
            value={collection}
            onChange={(e) => setCollection(e.target.value)}
            placeholder={DEFAULT_KNOWLEDGE_COLLECTION}
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Top K (1–50)</span>
          <input
            type="number"
            min={1}
            max={50}
            value={topK}
            onChange={(e) => setTopK(e.target.value)}
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
          />
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-slate-300">Min Score (0.0–1.0)</span>
          <input
            type="number"
            step="0.05"
            min={0}
            max={1}
            value={scoreThreshold}
            onChange={(e) => setScoreThreshold(e.target.value)}
            placeholder="Default"
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
        </label>
      </div>

      {mode === "qa" ? (
        <div className="space-y-4">
          <form onSubmit={(e) => void handleQaSubmit(e)} className="space-y-3">
            <label className="block space-y-1 text-xs">
              <span className="font-medium text-slate-300">Question</span>
              <textarea
                rows={3}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Ask a grounded operational question (e.g., How do I inspect CrashLoopBackOff events?)"
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <Button type="submit" variant="primary" isLoading={qaLoading}>
              {qaLoading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  <span>Generating grounded answer...</span>
                </>
              ) : (
                <span>Ask Knowledge Base</span>
              )}
            </Button>
          </form>

          {qaError ? (
            <ErrorAlert {...formatApiErrorMessage(qaError)} title="Knowledge Q&A failed" />
          ) : null}

          {qaResult ? (
            <div className="space-y-4 rounded-md border border-slate-800 bg-slate-950/60 p-4">
              {qaResult.abstained ? (
                <div
                  role="status"
                  className="flex items-start gap-3 rounded-md border border-amber-500/40 bg-amber-950/30 p-3.5 text-sm text-amber-100"
                >
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
                  <div className="space-y-1">
                    <p className="font-semibold text-amber-100">
                      Abstained — Insufficient Grounded Evidence
                    </p>
                    <p className="text-xs text-amber-200/90">{qaResult.answer}</p>
                    {qaResult.abstention_reason ? (
                      <p className="font-mono text-xs text-amber-300/80">
                        Reason: {qaResult.abstention_reason}
                      </p>
                    ) : null}
                  </div>
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="success">Grounded Answer</Badge>
                      {qaResult.provider ? (
                        <Badge variant="neutral">
                          {qaResult.provider}
                          {qaResult.model ? ` / ${qaResult.model}` : ""}
                        </Badge>
                      ) : null}
                      {qaResult.fallback_used ? (
                        <Badge variant="warning">Fallback provider</Badge>
                      ) : null}
                    </div>
                    <span className="text-xs text-slate-400">
                      {qaResult.included_chunks} of {qaResult.retrieved_chunks} retrieved chunks used
                    </span>
                  </div>
                  <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-100">
                    {qaResult.answer}
                  </p>
                </div>
              )}

              {qaResult.rejected_citations.length > 0 ? (
                <p className="text-xs text-amber-300">
                  Filtered {qaResult.rejected_citations.length} unverified citation reference(s):{" "}
                  <span className="font-mono">{qaResult.rejected_citations.join(", ")}</span>
                </p>
              ) : null}

              {qaResult.citations.length > 0 ? (
                <div className="space-y-2 border-t border-slate-800 pt-3">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-400">
                    Verified Citations ({qaResult.citations.length})
                  </h3>
                  <ul className="space-y-2">
                    {qaResult.citations.map((cit) => (
                      <li
                        key={cit.chunk_id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-3 py-2 text-xs"
                      >
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <BookOpen className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
                            <span className="font-medium text-slate-100">{cit.source_name}</span>
                            <Badge variant="accent">
                              Score {cit.similarity_score.toFixed(3)}
                            </Badge>
                            <span className="text-slate-400">
                              Chunk {cit.chunk_index + 1}/{cit.total_chunks}
                            </span>
                          </div>
                          <p className="font-mono text-[11px] text-slate-400">
                            doc:{cit.document_id} · chunk:{cit.chunk_id}
                          </p>
                        </div>
                        <Button
                          variant="secondary"
                          onClick={() => onInspectDocument(cit.document_id)}
                        >
                          <span>View Document</span>
                          <ExternalLink className="h-3 w-3" aria-hidden="true" />
                        </Button>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : (
        <div className="space-y-4">
          <form onSubmit={(e) => void handleSearchSubmit(e)} className="flex flex-col gap-3 sm:flex-row">
            <label className="sr-only" htmlFor="knowledge-semantic-query">
              Semantic search query
            </label>
            <input
              id="knowledge-semantic-query"
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search indexed knowledge chunks..."
              className="flex-1 rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
            <Button type="submit" variant="primary" isLoading={searchLoading}>
              {searchLoading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  <span>Searching...</span>
                </>
              ) : (
                <span>Search Knowledge</span>
              )}
            </Button>
          </form>

          {searchError ? (
            <ErrorAlert {...formatApiErrorMessage(searchError)} title="Semantic search failed" />
          ) : null}

          {searchResult ? (
            searchResult.hits.length === 0 ? (
              <EmptyState
                title="No matching chunks found"
                description={`No chunks matched in collection '${searchResult.collection}' above threshold ${searchResult.score_threshold}.`}
              />
            ) : (
              <div className="space-y-3">
                <p className="text-xs text-slate-400">
                  Showing {searchResult.total_hits} matching{" "}
                  {searchResult.total_hits === 1 ? "chunk" : "chunks"} in{" "}
                  <span className="font-mono text-slate-300">{searchResult.collection}</span>
                </p>
                {searchResult.hits.map((hit) => (
                  <div
                    key={hit.chunk_id}
                    className="space-y-2 rounded-md border border-slate-800 bg-slate-950/60 p-3.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="font-semibold text-slate-100">{hit.display_name}</span>
                        <span className="font-mono text-slate-400">{hit.safe_filename}</span>
                        <Badge variant="accent">Score {hit.similarity_score.toFixed(3)}</Badge>
                        <span className="text-slate-400">
                          Chunk {hit.chunk_index + 1}/{hit.total_chunks}
                        </span>
                      </div>
                      <Button
                        variant="ghost"
                        onClick={() => onInspectDocument(hit.document_id)}
                      >
                        <span>View Document</span>
                      </Button>
                    </div>
                    <p className="whitespace-pre-wrap text-sm text-slate-200">{hit.content}</p>
                    {Object.keys(hit.metadata).length > 0 ? (
                      <p className="font-mono text-[11px] text-slate-400">
                        Metadata: {JSON.stringify(hit.metadata)}
                      </p>
                    ) : null}
                  </div>
                ))}
              </div>
            )
          ) : null}
        </div>
      )}
    </Card>
  );
}
