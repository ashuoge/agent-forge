/** Shared DTOs mirroring the FastAPI schemas. */

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  size: number;
}

export interface UserInfo {
  id: string;
  tenant_id: string;
  email: string;
  role: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_at: string;
  user: UserInfo;
}

export interface AgentSpec {
  graph?: string;
  model?: { alias?: string; fallback?: string; max_tokens_budget?: number };
  prompts?: { system?: string; variables?: string[] };
  tools?: { allow?: string[]; deny?: string[] };
  limits?: { max_turns?: number; timeout_s?: number; cost_budget_usd?: number };
  memory?: Record<string, string>;
  evaluation?: Record<string, unknown>;
}

export interface Agent {
  id: string;
  name: string;
  graph_template: string;
  status: string;
  spec: AgentSpec;
  created_at: string;
}

export interface AgentVersion {
  id: string;
  agent_id: string;
  version: string;
  artifact_hash: string;
  status: string;
  parent_hash: string | null;
  prompt_refs: Record<string, string>;
  spec: AgentSpec;
  created_at: string;
}

export interface AgentCompileResponse {
  agent: Agent;
  version: AgentVersion;
  artifact_hash: string;
  created_agent: boolean;
  created_version: boolean;
}

export interface AgentScaffoldResponse {
  manifest_yaml: string;
  name: string;
  system_prompt: string;
  artifact_hash: string;
  attempts: number;
  notes: string[];
}

export interface DiffResponse {
  from_hash: string;
  to_hash: string;
  from_version: string;
  to_version: string;
  changed: boolean;
  changes: Array<Record<string, unknown>>;
  prompts: Array<Record<string, unknown>>;
  tools: Record<string, string[]>;
  sections: Record<string, Array<Record<string, unknown>>>;
}

export interface Slot {
  id: string;
  agent_id: string;
  version_id: string;
  traffic_pct: number;
  env: string;
}

export interface Tool {
  id: string;
  name: string;
  description: string;
  risk_level: string;
  status: string;
  endpoint_type: string;
  version: string;
  timeout_s: number;
  idempotent: boolean;
  required_permission: string;
  input_schema: Record<string, unknown>;
  mcp_server: string | null;
}

export interface McpServer {
  server: string;
  transport: string;
  tool_count: number;
}

export interface McpMountResponse {
  server: string;
  tools: Tool[];
}

export interface ToolTestResponse {
  tool: string;
  status: string;
  output: unknown;
  error: string | null;
  latency_ms: number;
  policy_decision: string | null;
}

export interface ToolAcl {
  id: string;
  agent_id: string;
  tool_id: string;
  allowed: boolean;
}

export interface Collection {
  id: string;
  name: string;
  embedding_model: string;
  chunk_config: Record<string, unknown>;
  created_at: string;
}

export interface Document {
  id: string;
  collection_id: string;
  filename: string;
  mime: string;
  size: number;
  status: string;
  error: string | null;
  checksum: string | null;
  created_at: string;
}

export interface Chunk {
  seq: number;
  text: string;
  page: number | null;
  heading: string | null;
  metadata: Record<string, unknown>;
}

export interface Injection {
  pattern: string;
  severity: string;
  excerpt: string;
}

export interface SearchHit {
  chunk_id: string;
  document_id: string;
  collection_id: string;
  filename: string;
  seq: number;
  score: number;
  page: number | null;
  heading: string | null;
  channels: string[];
  sanitized: boolean;
  text: string;
}

export interface SearchResponse {
  query: string;
  rewritten_queries: string[];
  channels: string[];
  injections: Injection[];
  chunks: SearchHit[];
}

export interface Citation {
  index: number;
  chunk_id: string;
  document_id: string;
  filename: string;
  page: number | null;
  heading: string | null;
  snippet: string;
}

export interface AnswerResponse {
  answer: string;
  refused: boolean;
  citations: Citation[];
  injections: Injection[];
}

export interface Dataset {
  id: string;
  name: string;
  version: string;
  item_count: number;
  source: string;
  created_at: string;
}

export interface EvalRun {
  id: string;
  dataset_id: string;
  agent_version_id: string | null;
  status: string;
  judge_version: string | null;
  config: Record<string, unknown>;
  metrics: Record<string, unknown>;
  started_at: string | null;
  finished_at: string | null;
}

export interface BadCase {
  id: string;
  question: string;
  expected: string | null;
  actual: string | null;
  failure_type: string | null;
  trace_id: string | null;
  scores: Record<string, unknown>;
}

export interface Calibration {
  judge_version: string;
  kappa: number;
  agreement: number;
  n: number;
  passed: boolean;
  labels_source: string;
  labels: string[];
}

export interface OnlineSample {
  id: string;
  question: string;
  answer: string;
  refused: boolean;
  session_id: string | null;
  trace_id: string;
  score: number | null;
  feedback: string | null;
  created_at: string;
}

export interface Span {
  id: string;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  name: string;
  kind: string;
  status: string;
  attributes: Record<string, unknown>;
  duration_ms: number | null;
  started_at: string;
}

export interface TraceNode {
  span: Span;
  children: TraceNode[];
}

export interface TraceSummary {
  trace_id: string;
  started_at: string;
  span_count: number;
  root_name: string | null;
  has_error: boolean;
}

export interface Trace {
  trace_id: string;
  spans: Span[];
  tree: TraceNode[];
}

export interface CostTotals {
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost: string;
  avg_cost_per_call: string;
}

export interface CostBreakdownRow {
  key: string;
  calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost: string;
}

export interface CostResponse {
  window_days: number;
  totals: CostTotals;
  breakdown: CostBreakdownRow[];
}

export interface BudgetUsage {
  period: string;
  budget: string;
  used: string;
  ratio: number;
}

export interface TenantBudget {
  tenant: {
    id: string;
    name: string;
    plan: string;
    budget_daily: string;
    budget_monthly: string;
    created_at: string;
  };
  daily: BudgetUsage;
  monthly: BudgetUsage;
}

export interface AuditEntry {
  id: string;
  actor_id: string | null;
  action: string;
  object_type: string | null;
  object_id: string | null;
  result: string;
  ip: string | null;
  request_id: string | null;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface AdminUser {
  id: string;
  email: string;
  role: string;
  status: string;
  created_at: string;
}

export interface ApiKeyRecord {
  id: string;
  scopes: string[];
  last_used_at: string | null;
  created_at: string;
}

export interface SessionRecord {
  id: string;
  agent_id: string | null;
  version_id: string | null;
  status: string;
  temporal_run_id: string | null;
  created_at: string;
  last_active_at: string;
  expires_at: string | null;
}

export interface MessageRecord {
  id: string;
  role: string;
  content: string;
  tokens: number;
  cost: string;
  trace_id: string | null;
  artifact_hash: string | null;
  created_at: string;
}

export interface SessionDetail extends SessionRecord {
  messages: MessageRecord[];
}

export interface RunResult {
  session_id: string;
  run_id: string;
  status: string;
  final: string;
  turns: number;
  tokens: number;
  cost: string;
  artifact_hash: string | null;
  trace_id: string;
  engine: string;
}

export interface ReadyStatus {
  status: string;
  checks: Record<string, string>;
  version: string;
  env: string;
  failed_dependencies?: string[];
}