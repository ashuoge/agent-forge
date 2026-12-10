import { useEffect, useState } from "react";
import { api, uploadFile } from "../api/client";
import type {
  AnswerResponse,
  Chunk,
  Collection,
  Document,
  SearchResponse,
} from "../api/types";
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorAlert,
  Field,
  JsonView,
  ProgressBar,
  TextArea,
  TextInput,
  formatBytes,
  formatDate,
  statusTone,
} from "../components/ui";

export default function KbPage() {
  const [collections, setCollections] = useState<Collection[]>([]);
  const [collectionId, setCollectionId] = useState<string>("");
  const [newCollection, setNewCollection] = useState("");
  const [documents, setDocuments] = useState<Document[]>([]);
  const [selectedDoc, setSelectedDoc] = useState<string>("");
  const [chunks, setChunks] = useState<Chunk[]>([]);
  const [uploadPercent, setUploadPercent] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [topK, setTopK] = useState(5);
  const [rerank, setRerank] = useState(false);
  const [searchResult, setSearchResult] = useState<SearchResponse | null>(null);
  const [answerQuery, setAnswerQuery] = useState("");
  const [answer, setAnswer] = useState<AnswerResponse | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function loadCollections(select?: string) {
    const page = await api.get<{ items: Collection[] }>("/api/v1/kb/collections?size=100");
    setCollections(page.items);
    const next = select ?? collectionId ?? page.items[0]?.id ?? "";
    if (next) {
      setCollectionId(next);
      await loadDocuments(next);
    }
  }

  async function loadDocuments(id: string) {
    const page = await api.get<{ items: Document[] }>(
      `/api/v1/kb/collections/${id}/documents?size=100`,
    );
    setDocuments(page.items);
  }

  useEffect(() => {
    loadCollections().catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!collectionId) return;
    const inFlight = documents.some((doc) =>
      ["pending", "processing", "queued", "indexing"].includes(doc.status),
    );
    if (!inFlight) return;
    const timer = setInterval(() => {
      loadDocuments(collectionId).catch(() => undefined);
    }, 3000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [documents, collectionId]);

  async function createCollection() {
    setBusy("collection");
    setError(null);
    try {
      const created = await api.post<Collection>("/api/v1/kb/collections", {
        name: newCollection,
      });
      setNewCollection("");
      await loadCollections(created.id);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function upload(file: File) {
    if (!collectionId) return;
    setBusy("upload");
    setError(null);
    setUploadPercent(0);
    try {
      await uploadFile<Document>(
        `/api/v1/kb/collections/${collectionId}/documents`,
        file,
        setUploadPercent,
      );
      await loadDocuments(collectionId);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
      setUploadPercent(null);
    }
  }

  async function previewChunks(documentId: string) {
    setBusy("chunks");
    setError(null);
    try {
      const rows = await api.get<Chunk[]>(`/api/v1/kb/documents/${documentId}/chunks?limit=20`);
      setChunks(rows);
      setSelectedDoc(documentId);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function reindex(documentId: string) {
    setBusy("reindex");
    setError(null);
    try {
      await api.post(`/api/v1/kb/documents/${documentId}/reindex?force=true`);
      await loadDocuments(collectionId);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function removeDocument(documentId: string) {
    setBusy("delete");
    setError(null);
    try {
      await api.del(`/api/v1/kb/documents/${documentId}`);
      if (selectedDoc === documentId) {
        setSelectedDoc("");
        setChunks([]);
      }
      await loadDocuments(collectionId);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function runSearch() {
    setBusy("search");
    setError(null);
    try {
      const result = await api.post<SearchResponse>("/api/v1/kb/search", {
        query,
        collection_id: collectionId || null,
        top_k: topK,
        rerank,
      });
      setSearchResult(result);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function runAnswer() {
    setBusy("answer");
    setError(null);
    try {
      const result = await api.post<AnswerResponse>("/api/v1/kb/answer", {
        query: answerQuery,
        collection_id: collectionId || null,
        top_k: topK,
      });
      setAnswer(result);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="mx-auto max-w-6xl px-8 py-6">
      <header className="mb-6">
        <h1 className="text-lg font-semibold">Knowledge base</h1>
        <p className="text-xs text-slate-500">
          Upload → ingestion status → chunk preview → retrieval debug → grounded answer.
        </p>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Card title="Collections">
          <div className="space-y-3">
            <div className="space-y-1">
              {collections.length === 0 ? (
                <Empty>No collections yet.</Empty>
              ) : (
                collections.map((collection) => (
                  <button
                    key={collection.id}
                    type="button"
                    onClick={() => {
                      setCollectionId(collection.id);
                      setChunks([]);
                      setSelectedDoc("");
                      loadDocuments(collection.id).catch(setError);
                    }}
                    className={`w-full rounded-md border px-3 py-2 text-left text-sm ${
                      collection.id === collectionId
                        ? "border-indigo-700 bg-indigo-950/30"
                        : "border-slate-800 hover:bg-slate-800"
                    }`}
                  >
                    <div className="truncate font-medium">{collection.name}</div>
                    <div className="text-xs text-slate-500">{collection.embedding_model}</div>
                  </button>
                ))
              )}
            </div>
            <Field label="New collection">
              <TextInput
                value={newCollection}
                onChange={(event) => setNewCollection(event.target.value)}
                placeholder="policy-docs"
              />
            </Field>
            <Button
              onClick={() => createCollection()}
              loading={busy === "collection"}
              disabled={!newCollection.trim()}
            >
              Create collection
            </Button>
          </div>
        </Card>

        <Card
          title="Documents"
          subtitle={collectionId ? "Ingestion runs in the background; status refreshes automatically." : undefined}
          className="lg:col-span-2"
        >
          {!collectionId ? (
            <Empty>Create or select a collection.</Empty>
          ) : (
            <>
              <label className="mb-3 flex cursor-pointer items-center justify-between gap-3 rounded-md border border-dashed border-slate-700 px-3 py-3 text-sm text-slate-400 hover:border-indigo-600">
                <span>Upload PDF, DOCX, Markdown, HTML, TXT, CSV or Excel</span>
                <span className="rounded-md bg-slate-800 px-2 py-1 text-xs text-slate-200">
                  choose file
                </span>
                <input
                  type="file"
                  className="hidden"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void upload(file);
                    event.target.value = "";
                  }}
                />
              </label>
              {uploadPercent !== null && (
                <div className="mb-3">
                  <ProgressBar ratio={uploadPercent / 100} />
                  <p className="mt-1 text-xs text-slate-500">uploading {uploadPercent}%</p>
                </div>
              )}
              {documents.length === 0 ? (
                <Empty>No documents in this collection.</Empty>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="text-slate-500">
                      <tr>
                        <th className="pb-2 pr-3">File</th>
                        <th className="pb-2 pr-3">Status</th>
                        <th className="pb-2 pr-3">Size</th>
                        <th className="pb-2 pr-3">Created</th>
                        <th className="pb-2 pr-3">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {documents.map((doc) => (
                        <tr key={doc.id} className="border-t border-slate-800">
                          <td className="py-2 pr-3">
                            <div className="max-w-[16rem] truncate">{doc.filename}</div>
                            {doc.error && <div className="text-rose-300">{doc.error}</div>}
                          </td>
                          <td className="py-2 pr-3">
                            <Badge tone={statusTone(doc.status)}>{doc.status}</Badge>
                          </td>
                          <td className="py-2 pr-3 text-slate-400">{formatBytes(doc.size)}</td>
                          <td className="py-2 pr-3 text-slate-500">{formatDate(doc.created_at)}</td>
                          <td className="py-2 pr-3">
                            <div className="flex flex-wrap gap-1">
                              <button
                                type="button"
                                onClick={() => previewChunks(doc.id)}
                                className="text-indigo-300 hover:underline"
                              >
                                chunks
                              </button>
                              <button
                                type="button"
                                onClick={() => reindex(doc.id)}
                                className="text-slate-300 hover:underline"
                              >
                                reindex
                              </button>
                              <button
                                type="button"
                                onClick={() => removeDocument(doc.id)}
                                className="text-rose-300 hover:underline"
                              >
                                delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </Card>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card
          title="Chunk preview"
          subtitle={selectedDoc ? `document ${selectedDoc.slice(0, 8)}` : "Select a document"}
        >
          {chunks.length === 0 ? (
            <Empty>Open “chunks” on a document.</Empty>
          ) : (
            <ol className="max-h-80 space-y-2 overflow-y-auto">
              {chunks.map((chunk) => (
                <li key={chunk.seq} className="rounded-md border border-slate-800 p-2 text-xs">
                  <div className="mb-1 flex justify-between text-slate-500">
                    <span>#{chunk.seq}</span>
                    <span>
                      {chunk.heading ? `${chunk.heading} · ` : ""}
                      {chunk.page ? `p.${chunk.page}` : ""}
                    </span>
                  </div>
                  <p className="whitespace-pre-wrap text-slate-300">{chunk.text}</p>
                </li>
              ))}
            </ol>
          )}
        </Card>

        <Card title="Grounded answer" subtitle="Citations are mandatory; out-of-scope questions are refused.">
          <div className="space-y-3">
            <TextArea
              rows={2}
              value={answerQuery}
              onChange={(event) => setAnswerQuery(event.target.value)}
              placeholder="What is the annual leave policy?"
            />
            <Button
              onClick={() => runAnswer()}
              loading={busy === "answer"}
              disabled={!answerQuery.trim()}
            >
              Ask
            </Button>
            {answer && (
              <div className="space-y-2 text-sm">
                <p className="whitespace-pre-wrap text-slate-200">{answer.answer}</p>
                {answer.refused && <Badge tone="warning">refused: no supporting evidence</Badge>}
                {answer.citations.length > 0 && (
                  <ul className="space-y-1 text-xs text-slate-400">
                    {answer.citations.map((citation) => (
                      <li key={citation.chunk_id} className="rounded bg-slate-950 p-2">
                        [{citation.index}] {citation.filename}
                        {citation.page ? ` · p.${citation.page}` : ""}
                        <p className="mt-1 line-clamp-3">{citation.snippet}</p>
                      </li>
                    ))}
                  </ul>
                )}
                {answer.injections.length > 0 && (
                  <div className="rounded border border-rose-900 bg-rose-950/40 p-2 text-xs text-rose-200">
                    <p className="font-medium">Prompt-injection attempts isolated before the model:</p>
                    <JsonView value={answer.injections} />
                  </div>
                )}
              </div>
            )}
          </div>
        </Card>
      </div>

      <Card
        title="Retrieval debug"
        subtitle="Inspect fused channels, scores and sanitization flags."
        className="mt-4"
      >
        <div className="flex flex-wrap items-end gap-3">
          <div className="min-w-[16rem] flex-1">
            <Field label="Query">
              <TextInput value={query} onChange={(event) => setQuery(event.target.value)} />
            </Field>
          </div>
          <Field label="top_k">
            <TextInput
              type="number"
              min={1}
              max={50}
              value={topK}
              onChange={(event) => setTopK(Number(event.target.value) || 5)}
              className="w-24"
            />
          </Field>
          <label className="flex items-center gap-2 pb-2 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={rerank}
              onChange={(event) => setRerank(event.target.checked)}
              className="h-3.5 w-3.5 accent-indigo-500"
            />
            rerank
          </label>
          <Button
            className="mb-0.5"
            onClick={() => runSearch()}
            loading={busy === "search"}
            disabled={!query.trim()}
          >
            Search
          </Button>
        </div>
        {searchResult && (
          <div className="mt-4 space-y-3">
            <div className="flex flex-wrap gap-2 text-xs text-slate-400">
              <Badge tone="info">{searchResult.chunks.length} hits</Badge>
              <span>channels: {searchResult.channels.join(" + ") || "—"}</span>
              {searchResult.rewritten_queries.length > 0 && (
                <span>rewrites: {searchResult.rewritten_queries.join(" | ")}</span>
              )}
            </div>
            {searchResult.injections.length > 0 && (
              <div className="rounded border border-amber-900 bg-amber-950/30 p-2 text-xs text-amber-200">
                <p className="font-medium">injections isolated</p>
                <JsonView value={searchResult.injections} />
              </div>
            )}
            <ol className="space-y-2">
              {searchResult.chunks.map((hit) => (
                <li key={hit.chunk_id} className="rounded-md border border-slate-800 p-2 text-xs">
                  <div className="flex flex-wrap justify-between gap-2 text-slate-500">
                    <span>
                      {hit.filename} · chunk {hit.seq}
                      {hit.page ? ` · p.${hit.page}` : ""}
                    </span>
                    <span>
                      score {hit.score.toFixed(4)} · {hit.channels.join("+")}
                      {hit.sanitized ? " · sanitized" : ""}
                    </span>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap text-slate-300">{hit.text}</p>
                </li>
              ))}
            </ol>
          </div>
        )}
      </Card>
    </div>
  );
}