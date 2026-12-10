import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type {
  Agent,
  AgentCompileResponse,
  AgentScaffoldResponse,
  AgentVersion,
  DiffResponse,
  Slot,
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
  formatDate,
  statusTone,
} from "../components/ui";

const BUILTIN_TOOLS = ["calculator", "kb_search", "sql_query", "http_fetch", "file_read"];

const EXAMPLE_YAML = `apiVersion: agentforge/v1
kind: Agent
metadata:
  name: my-agent
  version: 0.1.0
spec:
  graph: react
  model:
    alias: balanced
    fallback: cheap
  prompts:
    system: prompts/customer-support.system.md
  tools:
    allow: [calculator, kb_search]
    deny: [sql_query, file_read]
  limits:
    max_turns: 8
    timeout_s: 60
`;

function readYamlList(yaml: string, key: "allow" | "deny"): string[] {
  const match = new RegExp(`^\\s*${key}:\\s*\\[(.*?)\\]\\s*$`, "m").exec(yaml);
  if (!match) return [];
  return match[1]
    .split(",")
    .map((item) => item.trim().replace(/^["']|["']$/g, ""))
    .filter(Boolean);
}

function writeYamlList(yaml: string, key: "allow" | "deny", values: string[]): string {
  const replacement = `${key}: [${values.join(", ")}]`;
  const pattern = new RegExp(`^(\\s*)${key}:\\s*\\[.*?\\]\\s*$`, "m");
  if (!pattern.test(yaml)) return yaml;
  return yaml.replace(pattern, (_match, indent: string) => `${indent}${replacement}`);
}

export default function AgentsPage() {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [versions, setVersions] = useState<AgentVersion[]>([]);
  const [slots, setSlots] = useState<Slot[]>([]);
  const [yamlText, setYamlText] = useState(EXAMPLE_YAML);
  const [publishOnCreate, setPublishOnCreate] = useState(false);
  const [scaffoldDescription, setScaffoldDescription] = useState("");
  const [scaffoldGraph, setScaffoldGraph] = useState<"" | "react" | "rag_chat" | "plan_execute">(
    "",
  );
  const [scaffoldNotes, setScaffoldNotes] = useState<string[]>([]);
  const [diffFrom, setDiffFrom] = useState("");
  const [diffTo, setDiffTo] = useState("");
  const [diff, setDiff] = useState<DiffResponse | null>(null);
  const [publishVersion, setPublishVersion] = useState("");
  const [publishStatus, setPublishStatus] = useState<"staging" | "production">("production");
  const [rollbackVersion, setRollbackVersion] = useState("");
  const [rollbackEnv, setRollbackEnv] = useState("local");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const selected = agents.find((agent) => agent.id === selectedId) ?? null;
  const allow = useMemo(() => readYamlList(yamlText, "allow"), [yamlText]);
  const deny = useMemo(() => readYamlList(yamlText, "deny"), [yamlText]);

  async function loadAgents(select?: string) {
    const page = await api.get<{ items: Agent[] }>("/api/v1/agents?size=100");
    setAgents(page.items);
    const next = select ?? selectedId ?? page.items[0]?.id ?? "";
    if (next) await selectAgent(next);
  }

  async function selectAgent(agentId: string) {
    setSelectedId(agentId);
    setDiff(null);
    const [versionPage, slotRows] = await Promise.all([
      api.get<{ items: AgentVersion[] }>(`/api/v1/agents/${agentId}/versions?size=100`),
      api.get<Slot[]>(`/api/v1/agents/${agentId}/slots`),
    ]);
    setVersions(versionPage.items);
    setSlots(slotRows);
    if (versionPage.items.length >= 2) {
      setDiffFrom(versionPage.items[1].id);
      setDiffTo(versionPage.items[0].id);
    } else if (versionPage.items.length === 1) {
      setDiffFrom(versionPage.items[0].id);
      setDiffTo(versionPage.items[0].id);
    }
    setPublishVersion(versionPage.items[0]?.id ?? "");
    setRollbackVersion(versionPage.items[0]?.id ?? "");
  }

  useEffect(() => {
    loadAgents().catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function toggleTool(name: string) {
    const nextAllow = allow.includes(name) ? allow.filter((t) => t !== name) : [...allow, name];
    let nextDeny = deny.filter((t) => t !== name);
    if (!nextAllow.includes(name)) {
      nextDeny = [...nextDeny, name];
    }
    let updated = writeYamlList(yamlText, "allow", nextAllow);
    updated = writeYamlList(updated, "deny", nextDeny);
    setYamlText(updated);
  }

  async function createAgent() {
    setBusy("create");
    setError(null);
    try {
      const result = await api.post<AgentCompileResponse>("/api/v1/agents", {
        manifest_yaml: yamlText,
        publish: publishOnCreate,
      });
      await loadAgents(result.agent.id);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function scaffoldAgent() {
    setBusy("scaffold");
    setError(null);
    setScaffoldNotes([]);
    try {
      const result = await api.post<AgentScaffoldResponse>("/api/v1/agents/scaffold", {
        description: scaffoldDescription,
        graph: scaffoldGraph || null,
      });
      setYamlText(result.manifest_yaml);
      setScaffoldNotes([
        `generated ${result.name} in ${result.attempts} attempt(s) · ${result.artifact_hash.slice(0, 20)}…`,
        ...result.notes,
      ]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function runDiff() {
    if (!selected || !diffFrom || !diffTo) return;
    setBusy("diff");
    setError(null);
    try {
      const result = await api.getQ<DiffResponse>(`/api/v1/agents/${selected.id}/diff`, {
        from_version: diffFrom,
        to_version: diffTo,
      });
      setDiff(result);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function publishVersionAction() {
    if (!selected || !publishVersion) return;
    setBusy("publish");
    setError(null);
    try {
      await api.post(`/api/v1/agents/${selected.id}/publish`, {
        version_id: publishVersion,
        status: publishStatus,
      });
      await selectAgent(selected.id);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function rollbackVersionAction() {
    if (!selected || !rollbackVersion) return;
    setBusy("rollback");
    setError(null);
    try {
      await api.post(`/api/v1/agents/${selected.id}/rollback`, {
        version_id: rollbackVersion,
        env: rollbackEnv,
      });
      await selectAgent(selected.id);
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
          <h1 className="text-lg font-semibold">Agents</h1>
          <p className="text-xs text-slate-500">
            Compile agent.yaml into immutable behaviour versions, diff, publish and roll back.
          </p>
        </div>
        <Button variant="secondary" onClick={() => loadAgents().catch(setError)}>
          Refresh
        </Button>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Create from description" subtitle="Natural language → validated agent.yaml">
          <div className="space-y-3">
            <Field label="What should the agent do?">
              <TextArea
                rows={4}
                value={scaffoldDescription}
                onChange={(event) => setScaffoldDescription(event.target.value)}
                placeholder="A support agent that answers policy questions from the knowledge base and cites documents."
              />
            </Field>
            <Field label="Graph override" hint="Leave empty to let the model choose.">
              <Select
                value={scaffoldGraph}
                onChange={(event) =>
                  setScaffoldGraph(event.target.value as typeof scaffoldGraph)
                }
              >
                <option value="">auto</option>
                <option value="react">react</option>
                <option value="rag_chat">rag_chat</option>
                <option value="plan_execute">plan_execute</option>
              </Select>
            </Field>
            <Button
              onClick={() => scaffoldAgent()}
              loading={busy === "scaffold"}
              disabled={!scaffoldDescription.trim()}
            >
              Generate draft
            </Button>
            {scaffoldNotes.length > 0 && (
              <ul className="space-y-1 rounded-md border border-slate-800 bg-slate-950 p-3 text-xs text-slate-400">
                {scaffoldNotes.map((note) => (
                  <li key={note}>· {note}</li>
                ))}
              </ul>
            )}
          </div>
        </Card>

        <Card
          title="Compile agent.yaml"
          subtitle="The manifest is the source of truth; the hash identifies the version."
        >
          <div className="space-y-3">
            <TextArea
              rows={14}
              value={yamlText}
              onChange={(event) => setYamlText(event.target.value)}
              spellCheck={false}
            />
            <div>
              <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-400">
                Tool allow-list
              </p>
              <div className="flex flex-wrap gap-3">
                {BUILTIN_TOOLS.map((tool) => (
                  <label key={tool} className="flex items-center gap-1.5 text-xs text-slate-300">
                    <input
                      type="checkbox"
                      checked={allow.includes(tool)}
                      onChange={() => toggleTool(tool)}
                      className="h-3.5 w-3.5 accent-indigo-500"
                    />
                    {tool}
                  </label>
                ))}
              </div>
              {deny.length > 0 && (
                <p className="mt-1 text-[11px] text-slate-500">deny: {deny.join(", ")}</p>
              )}
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={publishOnCreate}
                onChange={(event) => setPublishOnCreate(event.target.checked)}
                className="h-3.5 w-3.5 accent-indigo-500"
              />
              Publish as production immediately
            </label>
            <div className="flex gap-2">
              <Button onClick={() => createAgent()} loading={busy === "create"}>
                Compile & register
              </Button>
              <Button variant="ghost" onClick={() => setYamlText(EXAMPLE_YAML)}>
                Reset example
              </Button>
            </div>
          </div>
        </Card>
      </div>

      <div className="mt-6 grid gap-4 lg:grid-cols-3">
        <Card title="Registered agents" className="lg:col-span-1">
          {agents.length === 0 ? (
            <Empty>No agents yet.</Empty>
          ) : (
            <ul className="space-y-2">
              {agents.map((agent) => (
                <li key={agent.id}>
                  <button
                    type="button"
                    onClick={() => selectAgent(agent.id).catch(setError)}
                    className={`w-full rounded-md border px-3 py-2 text-left text-sm ${
                      agent.id === selectedId
                        ? "border-indigo-700 bg-indigo-950/30"
                        : "border-slate-800 hover:bg-slate-800"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium">{agent.name}</span>
                      <Badge tone={statusTone(agent.status)}>{agent.status}</Badge>
                    </div>
                    <div className="mt-1 text-xs text-slate-500">
                      {agent.graph_template} · {formatDate(agent.created_at)}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title={selected ? `Versions · ${selected.name}` : "Versions"}
          subtitle={selected ? "Immutable artifacts ordered newest first." : undefined}
          className="lg:col-span-2"
        >
          {!selected ? (
            <Empty>Select an agent to inspect its behaviour versions.</Empty>
          ) : versions.length === 0 ? (
            <Empty>No versions registered.</Empty>
          ) : (
            <>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="text-slate-500">
                    <tr>
                      <th className="pb-2 pr-3">Version</th>
                      <th className="pb-2 pr-3">Status</th>
                      <th className="pb-2 pr-3">Artifact hash</th>
                      <th className="pb-2 pr-3">Created</th>
                    </tr>
                  </thead>
                  <tbody>
                    {versions.map((version) => (
                      <tr key={version.id} className="border-t border-slate-800">
                        <td className="py-2 pr-3 font-mono">{version.version}</td>
                        <td className="py-2 pr-3">
                          <Badge tone={statusTone(version.status)}>{version.status}</Badge>
                        </td>
                        <td className="py-2 pr-3 font-mono text-slate-400" title={version.artifact_hash}>
                          {version.artifact_hash.slice(0, 22)}…
                        </td>
                        <td className="py-2 pr-3 text-slate-500">
                          {formatDate(version.created_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="mt-4 grid gap-3 md:grid-cols-2">
                <div className="rounded-md border border-slate-800 p-3">
                  <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-400">
                    Diff versions
                  </p>
                  <div className="flex flex-col gap-2">
                    <Select value={diffFrom} onChange={(event) => setDiffFrom(event.target.value)}>
                      {versions.map((version) => (
                        <option key={version.id} value={version.id}>
                          from {version.version}
                        </option>
                      ))}
                    </Select>
                    <Select value={diffTo} onChange={(event) => setDiffTo(event.target.value)}>
                      {versions.map((version) => (
                        <option key={version.id} value={version.id}>
                          to {version.version}
                        </option>
                      ))}
                    </Select>
                    <Button variant="secondary" onClick={() => runDiff()} loading={busy === "diff"}>
                      Compare
                    </Button>
                  </div>
                </div>

                <div className="rounded-md border border-slate-800 p-3">
                  <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-400">
                    Promote / roll back
                  </p>
                  <div className="flex flex-col gap-2">
                    <div className="flex gap-2">
                      <Select
                        value={publishVersion}
                        onChange={(event) => setPublishVersion(event.target.value)}
                      >
                        {versions.map((version) => (
                          <option key={version.id} value={version.id}>
                            {version.version}
                          </option>
                        ))}
                      </Select>
                      <Select
                        value={publishStatus}
                        onChange={(event) =>
                          setPublishStatus(event.target.value as "staging" | "production")
                        }
                      >
                        <option value="production">production</option>
                        <option value="staging">staging</option>
                      </Select>
                    </div>
                    <Button onClick={() => publishVersionAction()} loading={busy === "publish"}>
                      Publish
                    </Button>
                    <div className="flex gap-2">
                      <Select
                        value={rollbackVersion}
                        onChange={(event) => setRollbackVersion(event.target.value)}
                      >
                        {versions.map((version) => (
                          <option key={version.id} value={version.id}>
                            {version.version}
                          </option>
                        ))}
                      </Select>
                      <TextInput
                        value={rollbackEnv}
                        onChange={(event) => setRollbackEnv(event.target.value)}
                        aria-label="environment"
                      />
                    </div>
                    <Button
                      variant="danger"
                      onClick={() => rollbackVersionAction()}
                      loading={busy === "rollback"}
                    >
                      Roll back (hot)
                    </Button>
                  </div>
                </div>
              </div>

              {diff && (
                <div className="mt-4">
                  <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-400">
                    Diff {diff.from_version} → {diff.to_version} ·{" "}
                    {diff.changed ? "changed" : "no changes"}
                  </p>
                  <JsonView value={diff} max={2400} />
                </div>
              )}
            </>
          )}
        </Card>
      </div>

      {selected && (
        <Card
          title="Traffic slots"
          subtitle="Runtime resolves the version per request; rollback does not restart the process."
          className="mt-4"
          actions={
            <Link to="/behavior" className="text-xs text-indigo-300 hover:underline">
              manage in Behavior admin
            </Link>
          }
        >
          {slots.length === 0 ? (
            <Empty>No slots configured.</Empty>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="pb-2 pr-3">Env</th>
                  <th className="pb-2 pr-3">Version</th>
                  <th className="pb-2 pr-3">Traffic</th>
                </tr>
              </thead>
              <tbody>
                {slots.map((slot) => (
                  <tr key={slot.id} className="border-t border-slate-800">
                    <td className="py-2 pr-3">{slot.env}</td>
                    <td className="py-2 pr-3 font-mono text-slate-400">
                      {slot.version_id.slice(0, 8)}
                    </td>
                    <td className="py-2 pr-3">{slot.traffic_pct}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      )}
    </div>
  );
}