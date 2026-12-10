import type { ReadyStatus } from "./types";

/**
 * Base URL of the AgentForge backend API.
 *
 * Empty by default: the browser talks to the same origin and the dev server / nginx
 * reverse-proxies `/api` and `/readyz` to the backend. That keeps one frontend build
 * valid in every environment; set `VITE_API_BASE_URL` only for a split-origin setup.
 */
export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";

const TOKEN_KEY = "agentforge.token";

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;
  requestId: string;

  constructor(status: number, code: string, message: string, details?: unknown, requestId = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

async function toApiError(res: Response): Promise<ApiError> {
  let body: Record<string, unknown> = {};
  try {
    body = (await res.json()) as Record<string, unknown>;
  } catch {
    // Non-JSON error body; keep the status text.
  }
  const code = typeof body.code === "string" ? body.code : `http_${res.status}`;
  const message =
    typeof body.message === "string" ? body.message : res.statusText || "Request failed";
  return new ApiError(res.status, code, message, body.details, String(body.request_id ?? ""));
}

function authHeaders(): Record<string, string> {
  const token = getToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  signal?: AbortSignal;
  headers?: Record<string, string>;
}

/** Typed JSON request helper; transparently attaches the JWT. */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, signal, headers = {} } = options;
  const init: RequestInit = {
    method,
    signal,
    headers: { ...authHeaders(), ...headers },
  };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { ...init.headers, "Content-Type": "application/json" };
  }
  const res = await fetch(`${API_BASE_URL}${path}`, init);
  if (!res.ok) {
    throw await toApiError(res);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

function withQuery(path: string, params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `${path}?${query}` : path;
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  getQ: <T>(path: string, params: Record<string, string | number | boolean | undefined>) =>
    request<T>(withQuery(path, params)),
  post: <T>(path: string, body?: unknown) => request<T>(path, { method: "POST", body }),
  patch: <T>(path: string, body?: unknown) => request<T>(path, { method: "PATCH", body }),
  put: <T>(path: string, body?: unknown) => request<T>(path, { method: "PUT", body }),
  del: <T>(path: string) => request<T>(path, { method: "DELETE" }),
};

/** Multipart upload with progress, used by the knowledge-base page. */
export function uploadFile<T>(
  path: string,
  file: File,
  onProgress?: (percent: number) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE_URL}${path}`);
    const token = getToken();
    if (token) {
      xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    }
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve((xhr.responseText ? JSON.parse(xhr.responseText) : undefined) as T);
      } else {
        let code = `http_${xhr.status}`;
        let message = xhr.statusText;
        try {
          const body = JSON.parse(xhr.responseText) as Record<string, unknown>;
          code = String(body.code ?? code);
          message = String(body.message ?? message);
        } catch {
          // keep defaults
        }
        reject(new ApiError(xhr.status, code, message || "Upload failed"));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "network_error", "Network error during upload"));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

// ------------------------------------------------------------------------ SSE

export interface SseEvent {
  type: string;
  data: Record<string, unknown>;
}

/** Parse `event:`/`data:` frames from a fetch body stream. */
async function* parseSse(body: ReadableStream<Uint8Array>): AsyncGenerator<SseEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const event = parseFrame(frame);
        if (event) yield event;
        boundary = buffer.indexOf("\n\n");
      }
    }
    const tail = parseFrame(buffer);
    if (tail) yield tail;
  } finally {
    reader.releaseLock();
  }
}

function parseFrame(frame: string): SseEvent | null {
  let type = "message";
  const dataLines: string[] = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) {
      type = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (!dataLines.length) return null;
  try {
    return { type, data: JSON.parse(dataLines.join("\n")) as Record<string, unknown> };
  } catch {
    return { type, data: { text: dataLines.join("\n") } };
  }
}

/** Stream one chat turn; calls `onEvent` for every SSE frame until `done`. */
export async function streamChat(
  sessionId: string,
  content: string,
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_BASE_URL}/api/v1/sessions/${sessionId}/messages`, {
    method: "POST",
    signal,
    headers: { ...authHeaders(), "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ content }),
  });
  if (!res.ok) {
    throw await toApiError(res);
  }
  if (!res.body) {
    throw new ApiError(500, "stream_unavailable", "The server did not return a stream");
  }
  for await (const event of parseSse(res.body)) {
    onEvent(event);
  }
}

/** Fetch backend readiness; used by the console status banner. */
export async function fetchReady(): Promise<ReadyStatus> {
  const res = await fetch(`${API_BASE_URL}/readyz`);
  return (await res.json()) as ReadyStatus;
}

/** Download the audit CSV (the browser cannot attach the JWT to a plain link). */
export async function downloadAuditCsv(): Promise<void> {
  const res = await fetch(`${API_BASE_URL}/api/v1/admin/audit/export`, {
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw await toApiError(res);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "audit-log.csv";
  anchor.click();
  URL.revokeObjectURL(url);
}