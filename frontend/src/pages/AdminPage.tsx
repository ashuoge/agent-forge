import { useEffect, useState } from "react";
import { api, downloadAuditCsv } from "../api/client";
import type {
  AdminUser,
  ApiKeyRecord,
  AuditEntry,
  CostResponse,
  TenantBudget,
} from "../api/types";
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorAlert,
  Field,
  JsonView,
  Pagination,
  ProgressBar,
  Select,
  TextInput,
  formatDate,
  statusTone,
} from "../components/ui";

const ROLES = ["owner", "admin", "developer", "viewer"];

export default function AdminPage() {
  const [budget, setBudget] = useState<TenantBudget | null>(null);
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [keys, setKeys] = useState<ApiKeyRecord[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [auditTotal, setAuditTotal] = useState(0);
  const [auditPage, setAuditPage] = useState(1);
  const [actionFilter, setActionFilter] = useState("");
  const [resultFilter, setResultFilter] = useState("");
  const [cost, setCost] = useState<CostResponse | null>(null);
  const [costDimension, setCostDimension] = useState("model");
  const [roleDraft, setRoleDraft] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function loadBudget() {
    setBudget(await api.get<TenantBudget>("/api/v1/admin/tenant"));
  }

  async function loadUsers() {
    const page = await api.get<{ items: AdminUser[] }>("/api/v1/admin/users?size=100");
    setUsers(page.items);
    setRoleDraft(Object.fromEntries(page.items.map((user) => [user.id, user.role])));
  }

  async function loadKeys() {
    const page = await api.get<{ items: ApiKeyRecord[] }>("/api/v1/admin/api-keys?size=100");
    setKeys(page.items);
  }

  async function loadAudit(page = auditPage) {
    const result = await api.getQ<{
      items: AuditEntry[];
      total: number;
    }>("/api/v1/admin/audit", {
      page,
      size: 20,
      action: actionFilter || undefined,
      result: resultFilter || undefined,
    });
    setAudit(result.items);
    setAuditTotal(result.total);
    setAuditPage(page);
  }

  async function loadCost(dimension = costDimension) {
    setCost(
      await api.getQ<CostResponse>("/api/v1/observability/cost", {
        dimension,
        days: 7,
      }),
    );
  }

  useEffect(() => {
    Promise.all([loadBudget(), loadUsers(), loadKeys(), loadAudit(1), loadCost()]).catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function saveRole(user: AdminUser) {
    setBusy(`role-${user.id}`);
    setError(null);
    try {
      const updated = await api.patch<AdminUser>(`/api/v1/admin/users/${user.id}`, {
        role: roleDraft[user.id],
      });
      setUsers((current) => current.map((row) => (row.id === updated.id ? updated : row)));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function exportCsv() {
    setBusy("export");
    setError(null);
    try {
      await downloadAuditCsv();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="mx-auto max-w-6xl px-8 py-6">
      <header className="mb-6">
        <h1 className="text-lg font-semibold">Admin</h1>
        <p className="text-xs text-slate-500">
          Tenant budgets, members, API keys, immutable audit trail and cost attribution.
        </p>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Budget" subtitle={budget ? `${budget.tenant.name} · ${budget.tenant.plan}` : undefined}>
          {!budget ? (
            <Empty>No budget data.</Empty>
          ) : (
            <div className="space-y-4">
              {[budget.monthly, budget.daily].map((usage) => (
                <div key={usage.period}>
                  <div className="mb-1 flex items-center justify-between text-xs">
                    <span className="text-slate-300">{usage.period}</span>
                    <span className="text-slate-400">
                      ${usage.used} / ${usage.budget}{" "}
                      <Badge tone={usage.ratio >= 0.8 ? "danger" : "neutral"}>
                        {(usage.ratio * 100).toFixed(1)}%
                      </Badge>
                    </span>
                  </div>
                  <ProgressBar ratio={usage.ratio} tone={usage.ratio >= 0.8 ? "danger" : "info"} />
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card
          title="Cost breakdown (7 days)"
          actions={
            <Select
              value={costDimension}
              onChange={(event) => {
                setCostDimension(event.target.value);
                loadCost(event.target.value).catch(setError);
              }}
            >
              <option value="model">by model</option>
              <option value="agent">by agent</option>
              <option value="artifact_hash">by artifact</option>
              <option value="alias">by alias</option>
            </Select>
          }
        >
          {!cost ? (
            <Empty>No cost data.</Empty>
          ) : (
            <>
              <div className="mb-3 flex flex-wrap gap-3 text-xs text-slate-400">
                <span>{cost.totals.calls} calls</span>
                <span>${cost.totals.cost} total</span>
                <span>${cost.totals.avg_cost_per_call} avg</span>
                <span>
                  {cost.totals.prompt_tokens + cost.totals.completion_tokens} tokens
                </span>
              </div>
              {cost.breakdown.length === 0 ? (
                <Empty>No metered calls in this window.</Empty>
              ) : (
                <table className="w-full text-left text-xs">
                  <thead className="text-slate-500">
                    <tr>
                      <th className="pb-2 pr-3">Key</th>
                      <th className="pb-2 pr-3">Calls</th>
                      <th className="pb-2 pr-3">Tokens</th>
                      <th className="pb-2 pr-3">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {cost.breakdown.map((row) => (
                      <tr key={row.key} className="border-t border-slate-800">
                        <td className="py-1 pr-3 font-mono text-slate-300">{row.key}</td>
                        <td className="py-1 pr-3 text-slate-400">{row.calls}</td>
                        <td className="py-1 pr-3 text-slate-400">
                          {row.prompt_tokens + row.completion_tokens}
                        </td>
                        <td className="py-1 pr-3 text-slate-400">${row.cost}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          )}
        </Card>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Members" subtitle="Role changes are audited.">
          {users.length === 0 ? (
            <Empty>No members.</Empty>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="pb-2 pr-3">Email</th>
                  <th className="pb-2 pr-3">Status</th>
                  <th className="pb-2 pr-3">Role</th>
                  <th className="pb-2 pr-3" />
                </tr>
              </thead>
              <tbody>
                {users.map((user) => (
                  <tr key={user.id} className="border-t border-slate-800">
                    <td className="py-1.5 pr-3 text-slate-300">{user.email}</td>
                    <td className="py-1.5 pr-3">
                      <Badge tone={statusTone(user.status)}>{user.status}</Badge>
                    </td>
                    <td className="py-1.5 pr-3">
                      <Select
                        value={roleDraft[user.id] ?? user.role}
                        onChange={(event) =>
                          setRoleDraft((current) => ({
                            ...current,
                            [user.id]: event.target.value,
                          }))
                        }
                      >
                        {ROLES.map((role) => (
                          <option key={role} value={role}>
                            {role}
                          </option>
                        ))}
                      </Select>
                    </td>
                    <td className="py-1.5 pr-3">
                      <Button
                        variant="secondary"
                        loading={busy === `role-${user.id}`}
                        disabled={(roleDraft[user.id] ?? user.role) === user.role}
                        onClick={() => saveRole(user)}
                      >
                        Save
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>

        <Card title="API keys" subtitle="Only hashes are stored; raw keys are shown once at creation.">
          {keys.length === 0 ? (
            <Empty>No API keys.</Empty>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="pb-2 pr-3">Id</th>
                  <th className="pb-2 pr-3">Scopes</th>
                  <th className="pb-2 pr-3">Last used</th>
                  <th className="pb-2 pr-3">Created</th>
                </tr>
              </thead>
              <tbody>
                {keys.map((key) => (
                  <tr key={key.id} className="border-t border-slate-800">
                    <td className="py-1.5 pr-3 font-mono text-slate-400">{key.id.slice(0, 8)}</td>
                    <td className="py-1.5 pr-3 text-slate-300">{key.scopes.join(", ")}</td>
                    <td className="py-1.5 pr-3 text-slate-500">{formatDate(key.last_used_at)}</td>
                    <td className="py-1.5 pr-3 text-slate-500">{formatDate(key.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      </div>

      <Card
        title="Audit trail"
        subtitle="Append-only at the database level; exportable as CSV."
        className="mt-4"
        actions={
          <Button variant="secondary" onClick={() => exportCsv()} loading={busy === "export"}>
            Export CSV
          </Button>
        }
      >
        <div className="mb-3 flex flex-wrap items-end gap-2">
          <Field label="Action (exact)">
            <TextInput
              value={actionFilter}
              onChange={(event) => setActionFilter(event.target.value)}
              placeholder="tool.invoke"
              className="w-56"
            />
          </Field>
          <Field label="Result">
            <Select value={resultFilter} onChange={(event) => setResultFilter(event.target.value)}>
              <option value="">any</option>
              <option value="success">success</option>
              <option value="failure">failure</option>
            </Select>
          </Field>
          <Button variant="secondary" onClick={() => loadAudit(1).catch(setError)}>
            Filter
          </Button>
        </div>
        {audit.length === 0 ? (
          <Empty>No audit entries.</Empty>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="text-slate-500">
                  <tr>
                    <th className="pb-2 pr-3">Time</th>
                    <th className="pb-2 pr-3">Action</th>
                    <th className="pb-2 pr-3">Object</th>
                    <th className="pb-2 pr-3">Result</th>
                    <th className="pb-2 pr-3">Request</th>
                    <th className="pb-2 pr-3">Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {audit.map((entry) => (
                    <tr key={entry.id} className="border-t border-slate-800 align-top">
                      <td className="py-1.5 pr-3 text-slate-500">{formatDate(entry.created_at)}</td>
                      <td className="py-1.5 pr-3 font-mono text-slate-300">{entry.action}</td>
                      <td className="py-1.5 pr-3 text-slate-400">
                        {entry.object_type ?? "—"}
                        {entry.object_id ? ` · ${entry.object_id.slice(0, 8)}` : ""}
                      </td>
                      <td className="py-1.5 pr-3">
                        <Badge tone={entry.result === "success" ? "success" : "danger"}>
                          {entry.result}
                        </Badge>
                      </td>
                      <td className="py-1.5 pr-3 font-mono text-slate-500">
                        {entry.request_id ?? "—"}
                      </td>
                      <td className="py-1.5 pr-3">
                        {Object.keys(entry.detail).length > 0 ? (
                          <details>
                            <summary className="cursor-pointer text-indigo-300">view</summary>
                            <div className="mt-1 w-72">
                              <JsonView value={entry.detail} max={400} />
                            </div>
                          </details>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination
              page={auditPage}
              size={20}
              total={auditTotal}
              onChange={(page) => loadAudit(page).catch(setError)}
            />
          </>
        )}
      </Card>
    </div>
  );
}