import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type { Agent, AgentVersion, Slot } from "../api/types";
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorAlert,
  Field,
  Select,
  TextInput,
  formatDate,
  statusTone,
} from "../components/ui";

interface SlotDraft {
  version_id: string;
  traffic_pct: number;
}

const ENVS = ["local", "staging", "prod"];

export default function BehaviorPage() {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agentId, setAgentId] = useState("");
  const [versions, setVersions] = useState<AgentVersion[]>([]);
  const [slots, setSlots] = useState<Slot[]>([]);
  const [env, setEnv] = useState("local");
  const [draft, setDraft] = useState<SlotDraft[]>([]);
  const [publishVersion, setPublishVersion] = useState("");
  const [publishStatus, setPublishStatus] = useState<"staging" | "production">("production");
  const [rollbackVersion, setRollbackVersion] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const selected = agents.find((agent) => agent.id === agentId) ?? null;
  const totalTraffic = useMemo(
    () => draft.reduce((sum, entry) => sum + (Number(entry.traffic_pct) || 0), 0),
    [draft],
  );

  async function loadAgents(select?: string) {
    const page = await api.get<{ items: Agent[] }>("/api/v1/agents?size=100");
    setAgents(page.items);
    const next = select || agentId || page.items[0]?.id || "";
    if (next) await selectAgent(next);
  }

  async function selectAgent(id: string) {
    setAgentId(id);
    const [versionPage, slotRows] = await Promise.all([
      api.get<{ items: AgentVersion[] }>(`/api/v1/agents/${id}/versions?size=100`),
      api.get<Slot[]>(`/api/v1/agents/${id}/slots`),
    ]);
    setVersions(versionPage.items);
    setSlots(slotRows);
    setPublishVersion(versionPage.items[0]?.id ?? "");
    setRollbackVersion(versionPage.items[0]?.id ?? "");
  }

  useEffect(() => {
    loadAgents().catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const existing = slots
      .filter((slot) => slot.env === env)
      .map((slot) => ({ version_id: slot.version_id, traffic_pct: slot.traffic_pct }));
    setDraft(
      existing.length
        ? existing
        : versions[0]
          ? [{ version_id: versions[0].id, traffic_pct: 100 }]
          : [],
    );
  }, [env, slots, versions]);

  function versionLabel(versionId: string): string {
    const version = versions.find((row) => row.id === versionId);
    if (!version) return versionId.slice(0, 8);
    return `${version.version} · ${version.artifact_hash.slice(0, 10)}…`;
  }

  function updateRow(index: number, patch: Partial<SlotDraft>) {
    setDraft((current) =>
      current.map((row, rowIndex) => (rowIndex === index ? { ...row, ...patch } : row)),
    );
  }

  function addRow() {
    const used = new Set(draft.map((row) => row.version_id));
    const candidate = versions.find((version) => !used.has(version.id)) ?? versions[0];
    if (!candidate) return;
    setDraft((current) => [...current, { version_id: candidate.id, traffic_pct: 0 }]);
  }

  function removeRow(index: number) {
    setDraft((current) => current.filter((_, rowIndex) => rowIndex !== index));
  }

  async function saveSlots() {
    if (!selected) return;
    if (totalTraffic !== 100) {
      setError(new Error(`Traffic must sum to 100%, currently ${totalTraffic}%.`));
      return;
    }
    setBusy("slots");
    setError(null);
    try {
      const rows = await api.put<Slot[]>(`/api/v1/agents/${selected.id}/slots`, {
        env,
        slots: draft.filter((row) => row.version_id),
      });
      setSlots(rows);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function publish() {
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

  async function rollback() {
    if (!selected || !rollbackVersion) return;
    setBusy("rollback");
    setError(null);
    try {
      await api.post(`/api/v1/agents/${selected.id}/rollback`, {
        version_id: rollbackVersion,
        env,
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
          <h1 className="text-lg font-semibold">Behavior admin</h1>
          <p className="text-xs text-slate-500">
            Traffic slots are resolved per request. Rollback swaps the hash in under 30s without a
            process restart.
          </p>
        </div>
        <Select value={agentId} onChange={(event) => selectAgent(event.target.value).catch(setError)}>
          {agents.map((agent) => (
            <option key={agent.id} value={agent.id}>
              {agent.name}
            </option>
          ))}
        </Select>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      {!selected ? (
        <Empty>No agents available.</Empty>
      ) : (
        <div className="mt-4 grid gap-4 lg:grid-cols-5">
          <Card title="Versions" className="lg:col-span-2">
            {versions.length === 0 ? (
              <Empty>No versions.</Empty>
            ) : (
              <ul className="space-y-1 text-xs">
                {versions.map((version) => (
                  <li
                    key={version.id}
                    className="rounded-md border border-slate-800 px-2 py-1.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-slate-200">{version.version}</span>
                      <Badge tone={statusTone(version.status)}>{version.status}</Badge>
                    </div>
                    <div className="mt-1 font-mono text-slate-500">
                      {version.artifact_hash.slice(0, 24)}…
                    </div>
                    <div className="text-slate-500">{formatDate(version.created_at)}</div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <div className="space-y-4 lg:col-span-3">
            <Card
              title="Traffic slots / canary"
              subtitle="Split traffic between versions; save is atomic per environment."
              actions={
                <Select value={env} onChange={(event) => setEnv(event.target.value)}>
                  {ENVS.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </Select>
              }
            >
              {draft.length === 0 ? (
                <Empty>No versions to route to.</Empty>
              ) : (
                <div className="space-y-2">
                  {draft.map((row, index) => (
                    <div key={`${row.version_id}-${index}`} className="flex items-center gap-2">
                      <Select
                        value={row.version_id}
                        onChange={(event) => updateRow(index, { version_id: event.target.value })}
                        className="flex-1"
                      >
                        {versions.map((version) => (
                          <option key={version.id} value={version.id}>
                            {versionLabel(version.id)}
                          </option>
                        ))}
                      </Select>
                      <TextInput
                        type="number"
                        min={0}
                        max={100}
                        value={row.traffic_pct}
                        onChange={(event) =>
                          updateRow(index, { traffic_pct: Number(event.target.value) || 0 })
                        }
                        className="w-24"
                      />
                      <span className="text-xs text-slate-500">%</span>
                      <Button variant="ghost" onClick={() => removeRow(index)}>
                        remove
                      </Button>
                    </div>
                  ))}
                  <div className="flex items-center justify-between pt-2 text-xs">
                    <span className={totalTraffic === 100 ? "text-emerald-300" : "text-amber-300"}>
                      total {totalTraffic}%
                    </span>
                    <div className="flex gap-2">
                      <Button variant="secondary" onClick={addRow}>
                        Add version
                      </Button>
                      <Button onClick={() => saveSlots()} loading={busy === "slots"}>
                        Save slots
                      </Button>
                    </div>
                  </div>
                </div>
              )}
              <p className="mt-3 text-xs text-slate-500">
                Canary playbook: start 5% on the candidate, watch error rate / p95 / cost, then
                25% and 100%. Save with 5% to begin.
              </p>
            </Card>

            <Card title="Promote & roll back" subtitle="Publishing changes the artifact status; rollback re-points a slot.">
              <div className="grid gap-3 md:grid-cols-2">
                <div className="space-y-2 rounded-md border border-slate-800 p-3">
                  <Field label="Publish version">
                    <Select
                      value={publishVersion}
                      onChange={(event) => setPublishVersion(event.target.value)}
                    >
                      {versions.map((version) => (
                        <option key={version.id} value={version.id}>
                          {versionLabel(version.id)}
                        </option>
                      ))}
                    </Select>
                  </Field>
                  <Field label="Target status">
                    <Select
                      value={publishStatus}
                      onChange={(event) =>
                        setPublishStatus(event.target.value as "staging" | "production")
                      }
                    >
                      <option value="production">production</option>
                      <option value="staging">staging</option>
                    </Select>
                  </Field>
                  <Button onClick={() => publish()} loading={busy === "publish"}>
                    Publish
                  </Button>
                </div>

                <div className="space-y-2 rounded-md border border-slate-800 p-3">
                  <Field label="Roll back to">
                    <Select
                      value={rollbackVersion}
                      onChange={(event) => setRollbackVersion(event.target.value)}
                    >
                      {versions.map((version) => (
                        <option key={version.id} value={version.id}>
                          {versionLabel(version.id)}
                        </option>
                      ))}
                    </Select>
                  </Field>
                  <Field label="Environment">
                    <Select value={env} onChange={(event) => setEnv(event.target.value)}>
                      {ENVS.map((name) => (
                        <option key={name} value={name}>
                          {name}
                        </option>
                      ))}
                    </Select>
                  </Field>
                  <Button
                    variant="danger"
                    onClick={() => rollback()}
                    loading={busy === "rollback"}
                  >
                    Roll back now
                  </Button>
                </div>
              </div>
            </Card>

            <Card title="Current slots (all environments)">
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
                        <td className="py-1.5 pr-3">{slot.env}</td>
                        <td className="py-1.5 pr-3 font-mono text-slate-400">
                          {versionLabel(slot.version_id)}
                        </td>
                        <td className="py-1.5 pr-3">{slot.traffic_pct}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
          </div>
        </div>
      )}
    </div>
  );
}