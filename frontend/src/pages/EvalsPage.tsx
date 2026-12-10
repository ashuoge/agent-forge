import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type {
  BadCase,
  Calibration,
  Dataset,
  EvalRun,
  OnlineSample,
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

interface GateResult {
  gate: string;
  metric: string;
  value: number;
  reference: number;
  delta: number;
  passed: boolean;
  message: string;
}

function metricsOf(run: EvalRun | null): Record<string, number> {
  if (!run) return {};
  const raw = run.metrics as {
    metrics?: Record<string, number>;
    gates?: { passed?: boolean; results?: GateResult[] };
  };
  return raw.metrics ?? {};
}

export default function EvalsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [selectedRun, setSelectedRun] = useState<EvalRun | null>(null);
  const [badCases, setBadCases] = useState<BadCase[]>([]);
  const [calibration, setCalibration] = useState<Calibration | null>(null);
  const [online, setOnline] = useState<OnlineSample[]>([]);
  const [datasetName, setDatasetName] = useState("golden-set");
  const [datasetVersion, setDatasetVersion] = useState("1");
  const [datasetFormat, setDatasetFormat] = useState<"jsonl" | "csv" | "json">("jsonl");
  const [datasetData, setDatasetData] = useState("");
  const [runDatasetId, setRunDatasetId] = useState("");
  const [runConfig, setRunConfig] = useState('{"top_k": 5}');
  const [compareA, setCompareA] = useState("");
  const [compareB, setCompareB] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function loadAll() {
    const [datasetPage, runPage] = await Promise.all([
      api.get<{ items: Dataset[] }>("/api/v1/evals/datasets?size=100"),
      api.get<{ items: EvalRun[] }>("/api/v1/evals/runs?size=50"),
    ]);
    setDatasets(datasetPage.items);
    setRuns(runPage.items);
    if (!runDatasetId && datasetPage.items.length) {
      setRunDatasetId(datasetPage.items[0].id);
    }
    if (!compareA && runPage.items.length) setCompareA(runPage.items[0].id);
    if (!compareB && runPage.items.length > 1) setCompareB(runPage.items[1].id);
    api
      .get<Calibration>("/api/v1/evals/judge/calibration")
      .then(setCalibration)
      .catch(() => setCalibration(null));
    api
      .get<{ items: OnlineSample[] }>("/api/v1/evals/online/queue?size=50")
      .then((page) => setOnline(page.items))
      .catch(() => setOnline([]));
  }

  useEffect(() => {
    loadAll().catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const active = runs.some((run) => ["pending", "running"].includes(run.status));
    if (!active) return;
    const timer = setInterval(() => {
      loadAll().catch(() => undefined);
    }, 3000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runs]);

  async function openRun(runId: string) {
    setSelectedRunId(runId);
    setBusy("run");
    setError(null);
    try {
      const [run, cases] = await Promise.all([
        api.get<EvalRun>(`/api/v1/evals/runs/${runId}`),
        api.get<{ items: BadCase[] }>(`/api/v1/evals/runs/${runId}/bad-cases?size=100`),
      ]);
      setSelectedRun(run);
      setBadCases(cases.items);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function createDataset() {
    setBusy("dataset");
    setError(null);
    try {
      await api.post<Dataset>("/api/v1/evals/datasets", {
        name: datasetName,
        version: datasetVersion,
        source: "hand",
        data: datasetData,
        format: datasetFormat,
      });
      setDatasetData("");
      await loadAll();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function triggerRun() {
    let config: unknown;
    try {
      config = runConfig.trim() ? JSON.parse(runConfig) : {};
    } catch {
      setError(new Error("Run config must be valid JSON."));
      return;
    }
    setBusy("trigger");
    setError(null);
    try {
      const run = await api.post<EvalRun>("/api/v1/evals/runs", {
        dataset_id: runDatasetId,
        config,
      });
      await loadAll();
      await openRun(run.id);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  async function promoteSample(sampleId: string) {
    if (!runDatasetId) {
      setError(new Error("Select a target dataset first."));
      return;
    }
    setBusy("promote");
    setError(null);
    try {
      await api.post(`/api/v1/evals/online/${sampleId}/promote`, {
        dataset_id: runDatasetId,
        tags: ["online"],
      });
      await loadAll();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  }

  const runA = runs.find((run) => run.id === compareA) ?? null;
  const runB = runs.find((run) => run.id === compareB) ?? null;
  const compareKeys = useMemo(() => {
    const keys = new Set<string>([
      ...Object.keys(metricsOf(runA)),
      ...Object.keys(metricsOf(runB)),
    ]);
    return Array.from(keys).sort();
  }, [runA, runB]);

  const gateResults = (selectedRun?.metrics as { gates?: { results?: GateResult[] } })?.gates
    ?.results;

  return (
    <div className="mx-auto max-w-6xl px-8 py-6">
      <header className="mb-6">
        <h1 className="text-lg font-semibold">Evaluation</h1>
        <p className="text-xs text-slate-500">
          Golden sets, asynchronous runs, three-tier gates, bad-case attribution and judge
          calibration.
        </p>
      </header>

      <ErrorAlert error={error} onDismiss={() => setError(null)} />

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Import a dataset" subtitle="JSONL, JSON or CSV. Cases include question/expected/relevant docs.">
          <div className="space-y-3">
            <div className="grid grid-cols-3 gap-2">
              <Field label="Name">
                <TextInput value={datasetName} onChange={(e) => setDatasetName(e.target.value)} />
              </Field>
              <Field label="Version">
                <TextInput
                  value={datasetVersion}
                  onChange={(e) => setDatasetVersion(e.target.value)}
                />
              </Field>
              <Field label="Format">
                <Select
                  value={datasetFormat}
                  onChange={(e) => setDatasetFormat(e.target.value as typeof datasetFormat)}
                >
                  <option value="jsonl">jsonl</option>
                  <option value="json">json</option>
                  <option value="csv">csv</option>
                </Select>
              </Field>
            </div>
            <Field label="Payload">
              <TextArea
                rows={8}
                value={datasetData}
                onChange={(e) => setDatasetData(e.target.value)}
                placeholder='{"question":"...","expected":"...","relevant_doc_ids":[],"tags":[]}'
              />
            </Field>
            <Button
              onClick={() => createDataset()}
              loading={busy === "dataset"}
              disabled={!datasetData.trim()}
            >
              Import
            </Button>
          </div>
        </Card>

        <Card title="Trigger a run" subtitle="Runs execute asynchronously; the table refreshes automatically.">
          <div className="space-y-3">
            <Field label="Dataset">
              <Select value={runDatasetId} onChange={(e) => setRunDatasetId(e.target.value)}>
                {datasets.map((dataset) => (
                  <option key={dataset.id} value={dataset.id}>
                    {dataset.name} v{dataset.version} · {dataset.item_count} cases
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Config (JSON)">
              <TextArea
                rows={4}
                value={runConfig}
                onChange={(e) => setRunConfig(e.target.value)}
                spellCheck={false}
              />
            </Field>
            <Button
              onClick={() => triggerRun()}
              loading={busy === "trigger"}
              disabled={!runDatasetId}
            >
              Start run
            </Button>
            <div className="rounded-md border border-slate-800 p-3 text-xs text-slate-400">
              {calibration ? (
                <>
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-slate-200">Judge calibration</span>
                    <Badge tone={calibration.passed ? "success" : "danger"}>
                      kappa {calibration.kappa.toFixed(3)}
                    </Badge>
                    <Badge tone="neutral">{calibration.judge_version}</Badge>
                  </div>
                  <p className="mt-1">
                    {calibration.n} labelled rows · agreement{" "}
                    {(calibration.agreement * 100).toFixed(1)}% ·{" "}
                    {calibration.passed ? "eligible for production" : "below the 0.6 floor"}
                  </p>
                </>
              ) : (
                <span>No judge calibration published yet.</span>
              )}
            </div>
          </div>
        </Card>
      </div>

      <Card title="Runs" className="mt-4" subtitle="Click a run to inspect gates and bad cases.">
        {runs.length === 0 ? (
          <Empty>No runs yet.</Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="pb-2 pr-3">Run</th>
                  <th className="pb-2 pr-3">Status</th>
                  <th className="pb-2 pr-3">Dataset</th>
                  <th className="pb-2 pr-3">Started</th>
                  <th className="pb-2 pr-3">Finished</th>
                  <th className="pb-2 pr-3" />
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr
                    key={run.id}
                    className={`border-t border-slate-800 ${
                      run.id === selectedRunId ? "bg-indigo-950/20" : ""
                    }`}
                  >
                    <td className="py-2 pr-3 font-mono text-slate-400">{run.id.slice(0, 8)}</td>
                    <td className="py-2 pr-3">
                      <Badge tone={statusTone(run.status)}>{run.status}</Badge>
                    </td>
                    <td className="py-2 pr-3 text-slate-400">{run.dataset_id.slice(0, 8)}</td>
                    <td className="py-2 pr-3 text-slate-500">{formatDate(run.started_at)}</td>
                    <td className="py-2 pr-3 text-slate-500">{formatDate(run.finished_at)}</td>
                    <td className="py-2 pr-3">
                      <button
                        type="button"
                        onClick={() => openRun(run.id)}
                        className="text-indigo-300 hover:underline"
                      >
                        inspect
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {selectedRun && (
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <Card
            title={`Run ${selectedRun.id.slice(0, 8)}`}
            subtitle={`status ${selectedRun.status}${selectedRun.judge_version ? ` · judge ${selectedRun.judge_version}` : ""}`}
            actions={
              <Button variant="secondary" onClick={() => setSelectedRun(null)}>
                Close
              </Button>
            }
          >
            <div className="space-y-3">
              <div>
                <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-400">
                  Metrics
                </p>
                <JsonView value={metricsOf(selectedRun)} max={1200} />
              </div>
              {gateResults && gateResults.length > 0 && (
                <div>
                  <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-400">
                    Gates
                  </p>
                  <ul className="space-y-1 text-xs">
                    {gateResults.map((gate) => (
                      <li
                        key={`${gate.gate}-${gate.metric}`}
                        className="rounded border border-slate-800 px-2 py-1"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span>
                            <Badge tone={gate.passed ? "success" : "danger"}>{gate.gate}</Badge>{" "}
                            <span className="font-mono text-slate-300">{gate.metric}</span>
                          </span>
                          <span className="text-slate-500">
                            {gate.value} vs {gate.reference} (Δ {gate.delta})
                          </span>
                        </div>
                        <p className="mt-1 text-slate-500">{gate.message}</p>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {!gateResults?.length && (
                <p className="text-xs text-slate-500">
                  No gate results stored for this run (e.g. still running or legacy run).
                </p>
              )}
            </div>
          </Card>

          <Card title="Bad cases" subtitle="Attribution: retrieval miss / wrong answer / tool failure / over budget / refusal.">
            {badCases.length === 0 ? (
              <Empty>No bad cases for this run.</Empty>
            ) : (
              <ul className="max-h-96 space-y-2 overflow-y-auto">
                {badCases.map((bad) => (
                  <li key={bad.id} className="rounded-md border border-slate-800 p-2 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium text-slate-200">{bad.question}</span>
                      <Badge tone="danger">{bad.failure_type ?? "unknown"}</Badge>
                    </div>
                    <p className="mt-1 text-slate-400">
                      expected: {bad.expected ?? "—"}
                    </p>
                    <p className="text-slate-400">actual: {bad.actual ?? "—"}</p>
                    {bad.trace_id && (
                      <Link
                        to={`/traces?trace=${encodeURIComponent(bad.trace_id)}`}
                        className="text-indigo-300 hover:underline"
                      >
                        open trace
                      </Link>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      )}

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Compare two runs" subtitle="Metric deltas computed client-side from stored run metrics.">
          <div className="flex flex-wrap gap-2">
            <Select value={compareA} onChange={(e) => setCompareA(e.target.value)} className="flex-1">
              <option value="">run A</option>
              {runs.map((run) => (
                <option key={run.id} value={run.id}>
                  {run.id.slice(0, 8)} · {run.status}
                </option>
              ))}
            </Select>
            <Select value={compareB} onChange={(e) => setCompareB(e.target.value)} className="flex-1">
              <option value="">run B</option>
              {runs.map((run) => (
                <option key={run.id} value={run.id}>
                  {run.id.slice(0, 8)} · {run.status}
                </option>
              ))}
            </Select>
          </div>
          {compareKeys.length === 0 ? (
            <Empty>Select two completed runs.</Empty>
          ) : (
            <table className="mt-3 w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="pb-2 pr-3">Metric</th>
                  <th className="pb-2 pr-3">A</th>
                  <th className="pb-2 pr-3">B</th>
                  <th className="pb-2 pr-3">Δ (B−A)</th>
                </tr>
              </thead>
              <tbody>
                {compareKeys.map((key) => {
                  const a = metricsOf(runA)[key];
                  const b = metricsOf(runB)[key];
                  const delta = (b ?? 0) - (a ?? 0);
                  return (
                    <tr key={key} className="border-t border-slate-800">
                      <td className="py-1 pr-3 font-mono text-slate-300">{key}</td>
                      <td className="py-1 pr-3 text-slate-400">{a ?? "—"}</td>
                      <td className="py-1 pr-3 text-slate-400">{b ?? "—"}</td>
                      <td
                        className={`py-1 pr-3 ${
                          delta < 0 ? "text-rose-300" : "text-emerald-300"
                        }`}
                      >
                        {delta > 0 ? "+" : ""}
                        {delta.toFixed(4)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </Card>

        <Card title="Online review queue" subtitle="Sampled live interactions; bad answers can be promoted to the golden set.">
          {online.length === 0 ? (
            <Empty>No sampled interactions yet.</Empty>
          ) : (
            <ul className="max-h-96 space-y-2 overflow-y-auto">
              {online.map((sample) => (
                <li key={sample.id} className="rounded-md border border-slate-800 p-2 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-slate-200">{sample.question}</span>
                    {sample.feedback && <Badge tone="warning">{sample.feedback}</Badge>}
                  </div>
                  <p className="mt-1 line-clamp-2 text-slate-400">{sample.answer}</p>
                  <div className="mt-1 flex items-center justify-between text-slate-500">
                    <span>{formatDate(sample.created_at)}</span>
                    <button
                      type="button"
                      onClick={() => promoteSample(sample.id)}
                      className="text-indigo-300 hover:underline"
                    >
                      promote to dataset
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}