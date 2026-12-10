import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type {
  McpMountResponse,
  McpServer,
  Tool,
  ToolAcl,
  ToolTestResponse,
} from "../api/types";
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorAlert,
  Field,
  JsonView,
  Select,
  TextArea,
  TextInput,
  statusTone,
} from "../components/ui";

export default function ToolsPage() {
  const [tools, setTools] = useState<Tool[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [argsText, setArgsText] = useState("{}");
  const [agentId, setAgentId] = useState("");
  const [testResult, setTestResult] = useState<ToolTestResponse | null>(null);
  const [acl, setAcl] = useState<ToolAcl[]>([]);
  const [aclAgentId, setAclAgentId] = useState("");
  const [aclAllowed, setAclAllowed] = useState(true);
  const [mcpServers, setMcpServers] = useState<McpServer[]>([]);
  const [mcpServer, setMcpServer] = useState("filesystem");
  const [mcpTransport, setMcpTransport] = useState<"streamable_http" | "stdio">(
    "streamable_http",
  );
  const [mcpUrl, setMcpUrl] = useState("http://localhost:9100/mcp");
  const [mcpCommand, setMcpCommand] = useState("npx");
  const [mcpArgs, setMcpArgs] = useState("-y @modelcontextprotocol/server-filesystem /tmp");
  const [mcpRisk, setMcpRisk] = useState<"low" | "medium" | "high">("medium");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const selected = useMemo(
    () => tools.find((tool) => tool.id === selectedId) ?? null,
    [tools, selectedId],
  );

  async function loadTools(select?: string) {
    const page = await api.get<{ items: Tool[] }>("/api/v1/tools?size=100");
    setTools(page.items);
    const next = select ?? selectedId ?? page.items[0]?.id ?? "";
    if (next) await loadAcl(next);
  }

  async function loadAcl(toolId: string) {
    setSelectedId(toolId);
    const rows = await api.get<ToolAcl[]>(`/api/v1/tools/${toolId}/acl`);
    setAcl(rows);
    setTestResult(null);
  }

  async function loadMcpServers() {
    setMcpServers(await api.get<McpServer[]>("/api/v1/tools/mcp"));
  }

  useEffect(() => {
    loadTools().catch(setError);
    loadMcpServers().catch(() => setMcpServers([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function mountMcp() {
    setBusy("mcp");
    setError(null);
    try {
      const body: Record<string, unknown> = {
        server: mcpServer,
        transport: mcpTransport,
        risk_level: mcpRisk,
      };
      if (mcpTransport === "streamable_http") {
        body.url = mcpUrl;
      } else {
        body.command = mcpCommand;
        body.args = mcpArgs.split(/\s+/).filter(Boolean);
      }
      await api.post<McpMountResponse>("/api/v1/tools/mcp/mount", body);
      await Promise.all([loadTools(), loadMcpServers()]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function unmountMcp(server: string) {
    setBusy(`unmount-${server}`);
    setError(null);
    try {
      await api.del(`/api/v1/tools/mcp/${encodeURIComponent(server)}`);
      await Promise.all([loadTools(), loadMcpServers()]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function syncBuiltins() {
    setBusy("sync");
    setError(null);
    try {
      await api.post("/api/v1/tools/sync");
      await loadTools();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function toggleStatus(tool: Tool) {
    setBusy("status");
    setError(null);
    try {
      const next = tool.status === "active" ? "disabled" : "active";
      const updated = await api.patch<Tool>(`/api/v1/tools/${tool.id}`, { status: next });
      setTools((current) => current.map((row) => (row.id === updated.id ? updated : row)));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function testTool() {
    if (!selected) return;
    let args: unknown;
    try {
      args = argsText.trim() ? JSON.parse(argsText) : {};
    } catch {
      setError(new Error("Arguments must be valid JSON."));
      return;
    }
    setBusy("test");
    setError(null);
    try {
      const result = await api.post<ToolTestResponse>(`/api/v1/tools/${selected.id}/test`, {
        args,
        agent_id: agentId || null,
      });
      setTestResult(result);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function saveAcl() {
    if (!selected || !aclAgentId) return;
    setBusy("acl");
    setError(null);
    try {
      const row = await api.put<ToolAcl>(`/api/v1/tools/${selected.id}/acl`, {
        agent_id: aclAgentId,
        allowed: aclAllowed,
      });
      setAcl((current) => [...current.filter((entry) => entry.agent_id !== row.agent_id), row]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="mx-auto max-w-6xl px-8 py-6">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold">Tools</h1>
          <p className="text-xs text-slate-500">
            Registry, agent ACLs and isolated test invocations (every call is audited).
          </p>
        </div>
        <Button variant="secondary" onClick={() => syncBuiltins()} loading={busy === "sync"}>
          Sync built-ins
        </Button>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      <div className="mt-4 grid gap-4 lg:grid-cols-5">
        <Card title="Registry" className="lg:col-span-3">
          {tools.length === 0 ? (
            <Empty>No tools registered. Run “Sync built-ins”.</Empty>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="text-slate-500">
                  <tr>
                    <th className="pb-2 pr-3">Name</th>
                    <th className="pb-2 pr-3">Risk</th>
                    <th className="pb-2 pr-3">Status</th>
                    <th className="pb-2 pr-3">Transport</th>
                    <th className="pb-2 pr-3">Timeout</th>
                    <th className="pb-2 pr-3">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {tools.map((tool) => (
                    <tr
                      key={tool.id}
                      className={`border-t border-slate-800 ${
                        tool.id === selectedId ? "bg-indigo-950/20" : ""
                      }`}
                    >
                      <td className="py-2 pr-3">
                        <button
                          type="button"
                          onClick={() => loadAcl(tool.id).catch(setError)}
                          className="font-mono text-indigo-300 hover:underline"
                        >
                          {tool.name}
                        </button>
                        <div className="max-w-[18rem] truncate text-slate-500">
                          {tool.description}
                        </div>
                      </td>
                      <td className="py-2 pr-3">
                        <Badge tone={tool.risk_level === "high" ? "danger" : "neutral"}>
                          {tool.risk_level}
                        </Badge>
                      </td>
                      <td className="py-2 pr-3">
                        <Badge tone={statusTone(tool.status)}>{tool.status}</Badge>
                      </td>
                      <td className="py-2 pr-3 text-slate-400">
                        {tool.endpoint_type}
                        {tool.mcp_server ? ` · ${tool.mcp_server}` : ""}
                      </td>
                      <td className="py-2 pr-3 text-slate-400">{tool.timeout_s}s</td>
                      <td className="py-2 pr-3">
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => {
                              void loadAcl(tool.id)
                                .then(() => setArgsText(skeletonArgs(tool)))
                                .catch(setError);
                            }}
                            className="text-slate-300 hover:underline"
                          >
                            test
                          </button>
                          <button
                            type="button"
                            onClick={() => toggleStatus(tool)}
                            className="text-slate-300 hover:underline"
                          >
                            {tool.status === "active" ? "disable" : "enable"}
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="mt-3 text-xs text-slate-500">
            {tools.length} tools · created records are tenant-scoped by the ORM filter.
          </p>
        </Card>

        <div className="space-y-4 lg:col-span-2">
          <Card
            title={selected ? `Test · ${selected.name}` : "Test invocation"}
            subtitle={selected ? selected.description : "Select a tool from the registry."}
          >
            {!selected ? (
              <Empty>Select a tool.</Empty>
            ) : (
              <div className="space-y-3">
                <Field label="Arguments (JSON)">
                  <TextArea
                    rows={4}
                    value={argsText}
                    onChange={(event) => setArgsText(event.target.value)}
                    spellCheck={false}
                  />
                </Field>
                <Field label="Agent id (optional)" hint="When set, the agent ACL is enforced.">
                  <TextInput
                    value={agentId}
                    onChange={(event) => setAgentId(event.target.value)}
                    placeholder="00000000-0000-0000-0000-000000000000"
                  />
                </Field>
                <Button onClick={() => testTool()} loading={busy === "test"}>
                  Invoke
                </Button>
                {testResult && (
                  <div className="space-y-2 text-xs">
                    <div className="flex flex-wrap gap-2">
                      <Badge tone={statusTone(testResult.status)}>{testResult.status}</Badge>
                      <span className="text-slate-400">{testResult.latency_ms} ms</span>
                      {testResult.policy_decision && (
                        <Badge tone="info">policy: {testResult.policy_decision}</Badge>
                      )}
                    </div>
                    {testResult.error && <p className="text-rose-300">{testResult.error}</p>}
                    <JsonView value={testResult.output} />
                  </div>
                )}
                <div className="rounded-md border border-slate-800 p-2">
                  <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-400">
                    Input schema
                  </p>
                  <JsonView value={selected.input_schema} max={800} />
                </div>
              </div>
            )}
          </Card>

          <Card title="Agent ACL" subtitle="Tenant × agent × tool grants.">
            {!selected ? (
              <Empty>Select a tool.</Empty>
            ) : (
              <div className="space-y-3">
                <div className="flex gap-2">
                  <TextInput
                    value={aclAgentId}
                    onChange={(event) => setAclAgentId(event.target.value)}
                    placeholder="agent UUID"
                  />
                  <label className="flex items-center gap-1 text-xs text-slate-300">
                    <input
                      type="checkbox"
                      checked={aclAllowed}
                      onChange={(event) => setAclAllowed(event.target.checked)}
                      className="h-3.5 w-3.5 accent-indigo-500"
                    />
                    allow
                  </label>
                  <Button onClick={() => saveAcl()} loading={busy === "acl"}>
                    Grant
                  </Button>
                </div>
                {acl.length === 0 ? (
                  <Empty>No explicit grants; the tool allow-list still applies.</Empty>
                ) : (
                  <ul className="space-y-1 text-xs">
                    {acl.map((entry) => (
                      <li
                        key={entry.id}
                        className="flex items-center justify-between rounded bg-slate-950 px-2 py-1"
                      >
                        <span className="font-mono text-slate-400">{entry.agent_id}</span>
                        <Badge tone={entry.allowed ? "success" : "danger"}>
                          {entry.allowed ? "allowed" : "denied"}
                        </Badge>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </Card>
        </div>
      </div>

      <Card
        title="MCP servers"
        subtitle="Mounted tools inherit the same ACL, policy, scheduling and audit path as built-ins."
        className="mt-4"
      >
        <div className="grid gap-4 lg:grid-cols-2">
          <div>
            <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-400">
              Mounted servers
            </p>
            {mcpServers.length === 0 ? (
              <Empty>No MCP servers mounted.</Empty>
            ) : (
              <ul className="space-y-1 text-xs">
                {mcpServers.map((entry) => (
                  <li
                    key={entry.server}
                    className="flex items-center justify-between rounded-md border border-slate-800 px-2 py-1.5"
                  >
                    <span>
                      <span className="font-mono text-slate-200">{entry.server}</span>
                      <span className="ml-2 text-slate-500">
                        {entry.transport} · {entry.tool_count} tools
                      </span>
                    </span>
                    <button
                      type="button"
                      onClick={() => unmountMcp(entry.server)}
                      disabled={busy === `unmount-${entry.server}`}
                      className="text-rose-300 hover:underline disabled:opacity-50"
                    >
                      unmount
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="space-y-2">
            <p className="text-xs font-medium uppercase tracking-wide text-slate-400">
              Mount a server
            </p>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Server name">
                <TextInput
                  value={mcpServer}
                  onChange={(event) => setMcpServer(event.target.value)}
                />
              </Field>
              <Field label="Transport">
                <Select
                  value={mcpTransport}
                  onChange={(event) =>
                    setMcpTransport(event.target.value as typeof mcpTransport)
                  }
                >
                  <option value="streamable_http">streamable_http</option>
                  <option value="stdio">stdio</option>
                </Select>
              </Field>
            </div>
            {mcpTransport === "streamable_http" ? (
              <Field label="URL" hint="Streamable HTTP endpoint of the MCP server.">
                <TextInput value={mcpUrl} onChange={(event) => setMcpUrl(event.target.value)} />
              </Field>
            ) : (
              <>
                <Field label="Command">
                  <TextInput
                    value={mcpCommand}
                    onChange={(event) => setMcpCommand(event.target.value)}
                  />
                </Field>
                <Field label="Arguments" hint="Whitespace-separated.">
                  <TextInput
                    value={mcpArgs}
                    onChange={(event) => setMcpArgs(event.target.value)}
                  />
                </Field>
              </>
            )}
            <Field label="Risk level" hint="High-risk tools also need an agent identity at call time.">
              <Select
                value={mcpRisk}
                onChange={(event) => setMcpRisk(event.target.value as typeof mcpRisk)}
              >
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </Select>
            </Field>
            <Button
              onClick={() => mountMcp()}
              loading={busy === "mcp"}
              disabled={!mcpServer.trim()}
            >
              Mount server
            </Button>
          </div>
        </div>
      </Card>

      <p className="mt-4 text-xs text-slate-500">
        Mounted tools are namespaced <span className="font-mono">server__tool</span> and can be
        allowed in an agent manifest like built-ins.
      </p>
    </div>
  );
}

function skeletonArgs(tool: Tool): string {
  const properties = (tool.input_schema as { properties?: Record<string, unknown> }).properties;
  if (!properties) return "{}";
  const skeleton: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(properties)) {
    const schema = value as { type?: string };
    if (schema.type === "string") skeleton[key] = "";
    else if (schema.type === "integer" || schema.type === "number") skeleton[key] = 0;
    else if (schema.type === "boolean") skeleton[key] = false;
  }
  return JSON.stringify(skeleton, null, 2);
}