import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { Span, Trace, TraceNode, TraceSummary } from "../api/types";
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorAlert,
  JsonView,
  Select,
  formatDate,
  statusTone,
} from "../components/ui";

function attr(span: Span, ...keys: string[]): string | null {
  for (const key of keys) {
    const value = span.attributes[key];
    if (value !== undefined && value !== null && value !== "") {
      return String(value);
    }
  }
  return null;
}

export default function TracesPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [summaries, setSummaries] = useState<TraceSummary[]>([]);
  const [selectedId, setSelectedId] = useState(searchParams.get("trace") ?? "");
  const [trace, setTrace] = useState<Trace | null>(null);
  const [hours, setHours] = useState(24);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function openTrace(traceId: string) {
    setSelectedId(traceId);
    setBusy(true);
    setError(null);
    try {
      const result = await api.get<Trace>(`/api/v1/traces/${traceId}`);
      setTrace(result);
      setSearchParams({ trace: traceId }, { replace: true });
    } catch (err) {
      setError(err);
      setTrace(null);
    } finally {
      setBusy(false);
    }
  }

  async function loadSummaries() {
    const rows = await api.get<TraceSummary[]>(`/api/v1/traces?hours=${hours}&limit=50`);
    setSummaries(rows);
  }

  useEffect(() => {
    loadSummaries().catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hours]);

  useEffect(() => {
    const fromQuery = searchParams.get("trace");
    if (fromQuery && fromQuery !== selectedId) {
      openTrace(fromQuery).catch(setError);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  return (
    <div className="mx-auto max-w-6xl px-8 py-6">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold">Traces</h1>
          <p className="text-xs text-slate-500">
            Span trees with model, token, cost and artifact-hash attributes (OTel GenAI naming).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Select value={hours} onChange={(event) => setHours(Number(event.target.value))}>
            <option value={1}>last 1h</option>
            <option value={6}>last 6h</option>
            <option value={24}>last 24h</option>
            <option value={168}>last 7d</option>
          </Select>
          <Button variant="secondary" onClick={() => loadSummaries().catch(setError)}>
            Refresh
          </Button>
        </div>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      <div className="mt-4 grid gap-4 lg:grid-cols-5">
        <Card title="Recent traces" className="lg:col-span-2">
          {summaries.length === 0 ? (
            <Empty>No traces in this window.</Empty>
          ) : (
            <ul className="max-h-[32rem] space-y-1 overflow-y-auto">
              {summaries.map((summary) => (
                <li key={summary.trace_id}>
                  <button
                    type="button"
                    onClick={() => openTrace(summary.trace_id)}
                    className={`w-full rounded-md border px-2 py-2 text-left text-xs ${
                      summary.trace_id === selectedId
                        ? "border-indigo-700 bg-indigo-950/30"
                        : "border-slate-800 hover:bg-slate-800"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-slate-300">
                        {summary.root_name ?? "trace"}
                      </span>
                      {summary.has_error ? (
                        <Badge tone="danger">error</Badge>
                      ) : (
                        <Badge tone="success">ok</Badge>
                      )}
                    </div>
                    <div className="mt-1 flex justify-between text-slate-500">
                      <span className="font-mono">{summary.trace_id.slice(0, 12)}</span>
                      <span>
                        {summary.span_count} spans · {formatDate(summary.started_at)}
                      </span>
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="Span tree"
          subtitle={selectedId ? `trace ${selectedId}` : "Select a trace"}
          className="lg:col-span-3"
        >
          {busy && <p className="text-xs text-slate-400">loading…</p>}
          {!trace ? (
            <Empty>Open a trace from the list.</Empty>
          ) : trace.tree.length === 0 ? (
            <Empty>Trace has no spans.</Empty>
          ) : (
            <div className="max-h-[32rem] space-y-2 overflow-y-auto">
              {trace.tree.map((node) => (
                <SpanNode key={node.span.id} node={node} depth={0} />
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

function SpanNode({ node, depth }: { node: TraceNode; depth: number }) {
  const { span } = node;
  const model = attr(span, "gen_ai.request.model", "gen_ai.response.model");
  const inputTokens = attr(span, "gen_ai.usage.input_tokens");
  const outputTokens = attr(span, "gen_ai.usage.output_tokens");
  const cost = attr(span, "agentforge.cost");
  const artifactHash = attr(span, "agentforge.artifact_hash");
  const tool = attr(span, "agentforge.tool");

  return (
    <div style={{ marginLeft: depth * 16 }}>
      <details
        className="rounded-md border border-slate-800 bg-slate-900/60 px-2 py-1.5 text-xs"
        open={depth === 0}
      >
        <summary className="flex cursor-pointer flex-wrap items-center gap-2">
          <Badge tone={statusTone(span.status)}>{span.kind}</Badge>
          <span className="font-mono text-slate-200">{span.name}</span>
          {span.duration_ms !== null && <span className="text-slate-500">{span.duration_ms} ms</span>}
          {model && <Badge tone="info">{model}</Badge>}
          {tool && <Badge tone="neutral">{tool}</Badge>}
        </summary>
        <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-slate-400">
          {inputTokens && <span>in {inputTokens} tok</span>}
          {outputTokens && <span>out {outputTokens} tok</span>}
          {cost && <span>cost ${cost}</span>}
          {artifactHash && (
            <span className="font-mono" title={artifactHash}>
              hash {artifactHash.slice(0, 20)}…
            </span>
          )}
          {span.parent_span_id && (
            <span className="font-mono">parent {span.parent_span_id.slice(0, 8)}</span>
          )}
        </div>
        <div className="mt-2">
          <p className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">attributes</p>
          <JsonView value={span.attributes} max={900} />
        </div>
      </details>
      {node.children.map((child) => (
        <div key={child.span.id} className="mt-2">
          <SpanNode node={child} depth={depth + 1} />
        </div>
      ))}
    </div>
  );
}