import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, streamChat } from "../api/client";
import type { Agent, RunResult, SessionRecord } from "../api/types";
import { Badge, Button, Card, ErrorAlert, Select, Spinner, statusTone } from "../components/ui";

interface KbResult {
  score: number;
  text: string;
  metadata?: Record<string, unknown>;
}

interface ChatItem {
  id: string;
  kind: "user" | "assistant" | "thought" | "tool_call" | "tool_result" | "error";
  text?: string;
  tool?: string;
  args?: unknown;
  status?: string;
  output?: unknown;
  error?: string;
  code?: string;
  meta?: RunResult;
  sources?: KbResult[];
}

let sequence = 0;
function nextId(): string {
  sequence += 1;
  return `item-${sequence}`;
}

function asText(value: unknown): string {
  return typeof value === "string" ? value : value == null ? "" : JSON.stringify(value, null, 2);
}

function summarize(value: unknown, max = 420): string {
  const text = asText(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

export default function ChatPage() {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agentId, setAgentId] = useState<string>("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [items, setItems] = useState<ChatItem[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [lastUserText, setLastUserText] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    api
      .get<{ items: Agent[] }>("/api/v1/agents?size=100")
      .then((page) => {
        setAgents(page.items);
        if (page.items.length && !agentId) {
          setAgentId(page.items[0].id);
        }
      })
      .catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [items, streaming]);

  function resetConversation() {
    abortRef.current?.abort();
    setSessionId(null);
    setItems([]);
    setError(null);
  }

  async function ensureSession(): Promise<string> {
    if (sessionId) return sessionId;
    const created = await api.post<SessionRecord>("/api/v1/sessions", {
      agent_id: agentId || null,
    });
    setSessionId(created.id);
    return created.id;
  }

  async function send(textOverride?: string) {
    const text = (textOverride ?? input).trim();
    if (!text || streaming) return;
    if (text.length > 8000) {
      setError(new Error("Message exceeds the 8000 character runtime limit."));
      return;
    }
    setError(null);
    setLastUserText(text);
    setInput("");
    setItems((current) => [...current, { id: nextId(), kind: "user", text }]);
    setStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;
    let assistantId: string | null = null;
    let assistantText = "";

    try {
      const activeSession = await ensureSession();
      await streamChat(
        activeSession,
        text,
        (event) => {
          if (event.type === "thought") {
            setItems((current) => [
              ...current,
              { id: nextId(), kind: "thought", text: asText(event.data.text) },
            ]);
          } else if (event.type === "token") {
            const delta = asText(event.data.text);
            assistantText += delta;
            if (assistantId === null) {
              const id = nextId();
              assistantId = id;
              setItems((current) => [...current, { id, kind: "assistant", text: delta }]);
            } else {
              const id = assistantId;
              setItems((current) =>
                current.map((item) => (item.id === id ? { ...item, text: assistantText } : item)),
              );
            }
          } else if (event.type === "tool_call") {
            setItems((current) => [
              ...current,
              {
                id: nextId(),
                kind: "tool_call",
                tool: asText(event.data.tool),
                args: event.data.args,
              },
            ]);
          } else if (event.type === "tool_result") {
            const output = event.data.output as { results?: KbResult[] } | undefined;
            const sources =
              Array.isArray(output?.results) && output.results.length ? output.results : undefined;
            setItems((current) => [
              ...current,
              {
                id: nextId(),
                kind: "tool_result",
                tool: asText(event.data.tool),
                status: asText(event.data.status),
                output: event.data.output,
                error: event.data.error ? asText(event.data.error) : undefined,
                sources,
              },
            ]);
          } else if (event.type === "error") {
            setItems((current) => [
              ...current,
              {
                id: nextId(),
                kind: "error",
                code: asText(event.data.code),
                text: asText(event.data.message),
              },
            ]);
          } else if (event.type === "done") {
            const meta = event.data as unknown as RunResult;
            if (!assistantText && meta.final) {
              const id = nextId();
              assistantId = id;
              setItems((current) => [
                ...current,
                { id, kind: "assistant", text: meta.final, meta },
              ]);
            } else if (assistantId) {
              const id = assistantId;
              setItems((current) =>
                current.map((item) => (item.id === id ? { ...item, meta } : item)),
              );
            } else {
              setItems((current) => [...current, { id: nextId(), kind: "assistant", meta }]);
            }
          }
        },
        controller.signal,
      );
    } catch (err) {
      if (controller.signal.aborted) {
        setItems((current) => [
          ...current,
          { id: nextId(), kind: "thought", text: "— interrupted by user —" },
        ]);
      } else {
        setError(err);
      }
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  }

  const activeAgent = agents.find((agent) => agent.id === agentId);

  return (
    <div className="flex h-screen flex-col">
      <header className="border-b border-slate-800 px-8 py-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold">Chat</h1>
            <p className="text-xs text-slate-500">
              Streaming SSE · tool cards · citations · interrupt & resend
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Select
              value={agentId}
              onChange={(event) => {
                setAgentId(event.target.value);
                resetConversation();
              }}
              className="w-64"
            >
              <option value="">default runtime spec</option>
              {agents.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name} ({agent.graph_template})
                </option>
              ))}
            </Select>
            <Button variant="secondary" onClick={resetConversation}>
              New session
            </Button>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-slate-500">
          <span>session: {sessionId ? sessionId.slice(0, 8) : "not started"}</span>
          {activeAgent && <span>artifact source: {activeAgent.name}</span>}
          {streaming && (
            <span className="flex items-center gap-1 text-indigo-300">
              <Spinner className="h-3 w-3" /> streaming
            </span>
          )}
        </div>
      </header>

      <div className="mx-auto flex w-full max-w-4xl flex-1 flex-col overflow-hidden px-6 py-4">
        <div className="flex-1 space-y-4 overflow-y-auto pb-4">
          {!items.length && (
            <Card>
              <div className="space-y-3 text-sm text-slate-400">
                <p className="font-medium text-slate-200">Ask the agent a question.</p>
                <p>
                  Every turn is a single SSE stream. Tool calls, tool results, thinking steps and the
                  final answer arrive as separate events, so the timeline below mirrors the actual
                  runtime path.
                </p>
                {!agents.length && (
                  <p className="text-amber-300">
                    No agents registered yet — the default runtime spec will be used.{" "}
                    <Link to="/agents" className="underline">
                      Create a behaviour artifact
                    </Link>
                    .
                  </p>
                )}
              </div>
            </Card>
          )}
          {items.map((item) => (
            <ChatRow key={item.id} item={item} />
          ))}
          <div ref={bottomRef} />
        </div>

        <ErrorAlert error={error} onDismiss={() => setError(null)} />

        <div className="mt-3 rounded-lg border border-slate-800 bg-slate-900 p-3">
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                void send();
              }
            }}
            rows={3}
            maxLength={8000}
            placeholder="Ask a question… (Enter to send, Shift+Enter for a new line)"
            className="w-full resize-none bg-transparent text-sm text-slate-100 placeholder:text-slate-500 focus:outline-none"
          />
          <div className="mt-2 flex items-center justify-between text-xs text-slate-500">
            <span>{input.length}/8000</span>
            <div className="flex gap-2">
              {lastUserText && !streaming && (
                <Button variant="ghost" onClick={() => void send(lastUserText)}>
                  Resend last
                </Button>
              )}
              {streaming ? (
                <Button
                  variant="danger"
                  onClick={() => {
                    abortRef.current?.abort();
                  }}
                >
                  Stop
                </Button>
              ) : (
                <Button onClick={() => void send()} disabled={!input.trim()}>
                  Send
                </Button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function ChatRow({ item }: { item: ChatItem }) {
  if (item.kind === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[80%] whitespace-pre-wrap rounded-lg bg-indigo-600 px-4 py-2 text-sm text-white">
          {item.text}
        </div>
      </div>
    );
  }

  if (item.kind === "thought") {
    return (
      <div className="flex items-start gap-2 text-xs text-slate-500">
        <span className="mt-0.5 rounded bg-slate-800 px-1.5 py-0.5 uppercase tracking-wide">
          thinking
        </span>
        <span className="whitespace-pre-wrap italic">{item.text}</span>
      </div>
    );
  }

  if (item.kind === "tool_call") {
    return (
      <div className="rounded-lg border border-amber-900/70 bg-amber-950/20 p-3 text-sm">
        <div className="flex items-center gap-2">
          <Badge tone="warning">tool call</Badge>
          <span className="font-mono text-amber-200">{item.tool}</span>
        </div>
        <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words text-xs text-slate-400">
          {summarize(item.args)}
        </pre>
      </div>
    );
  }

  if (item.kind === "tool_result") {
    return (
      <div className="rounded-lg border border-slate-700 bg-slate-900 p-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={statusTone(item.status ?? "")}>{item.status ?? "result"}</Badge>
          <span className="font-mono text-slate-300">{item.tool}</span>
        </div>
        {item.error && <p className="mt-2 text-xs text-rose-300">{item.error}</p>}
        {item.output !== undefined && item.output !== null && (
          <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words text-xs text-slate-400">
            {summarize(item.output)}
          </pre>
        )}
        {item.sources && (
          <div className="mt-3 border-t border-slate-800 pt-2">
            <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">
              Retrieved passages
            </p>
            <ul className="space-y-1 text-xs text-slate-400">
              {item.sources.map((source, index) => {
                const filename = String(source.metadata?.filename ?? "document");
                const page = source.metadata?.page;
                return (
                  <li key={index} className="rounded bg-slate-950 p-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-slate-300">
                        [{index + 1}] {filename}
                        {page !== undefined && page !== null ? ` · p.${String(page)}` : ""}
                      </span>
                      <span className="shrink-0 text-slate-500">
                        score {source.score.toFixed(3)}
                      </span>
                    </div>
                    <p className="mt-1 line-clamp-3 whitespace-pre-wrap">{source.text}</p>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </div>
    );
  }

  if (item.kind === "error") {
    return (
      <div className="rounded-lg border border-rose-900 bg-rose-950/40 p-3 text-sm text-rose-200">
        <p className="font-medium">{item.code || "error"}</p>
        <p className="mt-1 whitespace-pre-wrap text-xs">{item.text}</p>
      </div>
    );
  }

  return (
    <div className="flex justify-start">
      <div className="max-w-[85%] rounded-lg border border-slate-800 bg-slate-900 px-4 py-3 text-sm">
        <p className="whitespace-pre-wrap text-slate-100">{item.text}</p>
        {item.meta && (
          <div className="mt-3 flex flex-wrap items-center gap-3 border-t border-slate-800 pt-2 text-[11px] text-slate-500">
            <span>status {item.meta.status}</span>
            <span>{item.meta.turns} turns</span>
            <span>{item.meta.tokens} tokens</span>
            <span>${item.meta.cost}</span>
            {item.meta.artifact_hash && (
              <span className="font-mono" title={item.meta.artifact_hash}>
                hash {item.meta.artifact_hash.slice(0, 18)}…
              </span>
            )}
            {item.meta.trace_id && (
              <Link
                to={`/traces?trace=${encodeURIComponent(item.meta.trace_id)}`}
                className="text-indigo-300 hover:underline"
              >
                view trace
              </Link>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

