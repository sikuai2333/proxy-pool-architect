export type ApiErrorCode = "timeout" | "network" | "http";

export class ApiError extends Error {
  readonly status: number;
  readonly code: ApiErrorCode;
  readonly detail: string;

  constructor(message: string, status: number, code: ApiErrorCode = "http", detail = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

type QueryValue = string | number | boolean | null | undefined;

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Record<string, QueryValue>;
  timeoutMs?: number;
  skipUnauthorizedHandler?: boolean;
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "/api").replace(/\/+$/, "") || "/api";
const DEFAULT_TIMEOUT_MS = (() => {
  const raw = Number(import.meta.env.VITE_API_REQUEST_TIMEOUT_MS ?? 15000);
  return Number.isFinite(raw) && raw > 0 ? raw : 15000;
})();

let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null) {
  unauthorizedHandler = handler;
}

export function buildApiUrl(path: string, query?: Record<string, QueryValue>): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const params = new URLSearchParams();
  if (query) {
    Object.entries(query).forEach(([key, value]) => {
      if (value === null || value === undefined || value === "") {
        return;
      }
      params.set(key, String(value));
    });
  }
  const search = params.toString();
  return `${API_BASE}${normalizedPath}${search ? `?${search}` : ""}`;
}

async function parseErrorDetail(response: Response): Promise<string> {
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string") {
        return payload.detail;
      }
      if (Array.isArray(payload.detail)) {
        return payload.detail
          .map((item) =>
            item && typeof item === "object" && "msg" in item
              ? String((item as { msg: unknown }).msg)
              : String(item)
          )
          .join("; ");
      }
    } catch {
      // fall through to text
    }
  }
  try {
    return (await response.text()) || `HTTP ${response.status}`;
  } catch {
    return `HTTP ${response.status}`;
  }
}

async function request<T>(path: string, options: RequestOptions, parse: "json" | "text"): Promise<T> {
  const controller = new AbortController();
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const timer = globalThis.setTimeout(() => controller.abort(), timeoutMs);
  const hasBody = options.body !== undefined;
  let response: Response;
  try {
    response = await fetch(buildApiUrl(path, options.query), {
      method: options.method ?? "GET",
      credentials: "include",
      headers: {
        Accept: parse === "json" ? "application/json" : "application/json, text/plain, application/yaml",
        ...(hasBody ? { "Content-Type": "application/json" } : {})
      },
      body: hasBody ? JSON.stringify(options.body) : undefined,
      signal: controller.signal
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("timeout", 0, "timeout");
    }
    throw new ApiError("network", 0, "network");
  } finally {
    globalThis.clearTimeout(timer);
  }

  if (response.status === 401 && !options.skipUnauthorizedHandler) {
    unauthorizedHandler?.();
    throw new ApiError("unauthorized", 401, "http", "unauthorized");
  }

  if (!response.ok) {
    const detail = await parseErrorDetail(response);
    throw new ApiError(detail, response.status, "http", detail);
  }

  if (parse === "text") {
    return (await response.text()) as T;
  }
  if (response.status === 204) {
    return undefined as T;
  }
  const text = await response.text();
  if (!text) {
    return undefined as T;
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError("invalid response", response.status, "http", "invalid response");
  }
}

export function apiGet<T>(path: string, options: Omit<RequestOptions, "method" | "body"> = {}): Promise<T> {
  return request<T>(path, { ...options, method: "GET" }, "json");
}

export function apiPost<T>(path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  return request<T>(path, { ...options, method: "POST", body }, "json");
}

export function apiPut<T>(path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  return request<T>(path, { ...options, method: "PUT", body }, "json");
}

export function apiPatch<T>(path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  return request<T>(path, { ...options, method: "PATCH", body }, "json");
}

export function apiDelete<T>(path: string, options: RequestOptions = {}): Promise<T> {
  return request<T>(path, { ...options, method: "DELETE" }, "json");
}

export function apiGetText(path: string, options: Omit<RequestOptions, "method" | "body"> = {}): Promise<string> {
  return request<string>(path, { ...options, method: "GET" }, "text");
}
