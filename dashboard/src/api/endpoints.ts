import { apiDelete, apiGet, apiGetText, apiPatch, apiPost, apiPut } from "./http";
import type {
  ApiKey,
  ApiKeyCreated,
  ApiKeyInput,
  ApiKeySubscriptionToken,
  ApiKeyUsage,
  AuthSessionStatus,
  CleanupRunResult,
  CleanupSettings,
  ConfigImportResult,
  DashboardSettings,
  DashboardStats,
  EventLogEntry,
  FetchSource,
  FetchSourceInput,
  FetchSourceRunResult,
  GeoSummary,
  PaginatedResponse,
  ProviderSummary,
  ProxyEndpoint,
  ProxyFilterOptions,
  ProxyListQuery,
  ProxyRule,
  ProxyRuleInput,
  ProxyUrlImportFileType,
  ProxyUrlImportResult,
  RuleTestRequest,
  RuleTestResult,
  SecuritySettings,
  SecuritySettingsInput,
  SelectionPolicy,
  SourceHealthItem,
  ValidationJob
} from "../types";

// ── auth ────────────────────────────────────────────────────────────────────

export function fetchSession(): Promise<AuthSessionStatus> {
  return apiGet<AuthSessionStatus>("/auth/session", { skipUnauthorizedHandler: true });
}

export function logout(): Promise<AuthSessionStatus> {
  return apiPost<AuthSessionStatus>("/auth/logout", undefined, {
    skipUnauthorizedHandler: true
  });
}

// ── overview / proxies ──────────────────────────────────────────────────────

export function fetchStats(): Promise<DashboardStats> {
  return apiGet<DashboardStats>("/stats");
}

export function fetchProxyList(
  query: ProxyListQuery
): Promise<{ items: ProxyEndpoint[]; total: number; limit: number; offset: number }> {
  return apiGet("/proxy/list", {
    query: {
      pool: query.pool,
      scheme: query.scheme,
      anonymity: query.anonymity,
      country: query.country,
      source: query.source,
      q: query.q,
      min_score: query.min_score,
      limit: query.limit,
      offset: query.offset
    }
  });
}

export function fetchProxy(proxyId: string): Promise<ProxyEndpoint> {
  return apiGet<ProxyEndpoint>(`/proxy/${encodeURIComponent(proxyId)}`);
}

export function deleteProxy(proxyId: string): Promise<{ proxy_id: string; deleted: boolean }> {
  return apiDelete(`/proxy/${encodeURIComponent(proxyId)}`);
}

export function fetchProxyFilterOptions(): Promise<ProxyFilterOptions> {
  return apiGet<ProxyFilterOptions>("/proxy/options");
}

export function importProxyUrl(
  url: string,
  fileType: ProxyUrlImportFileType
): Promise<ProxyUrlImportResult> {
  return apiPost<ProxyUrlImportResult>("/providers/import-url", {
    url,
    file_type: fileType
  });
}

// ── providers / sources ─────────────────────────────────────────────────────

export async function fetchProviders(): Promise<ProviderSummary[]> {
  const response = await apiGet<{ items: ProviderSummary[] }>("/providers");
  return response.items;
}

export async function fetchSources(): Promise<FetchSource[]> {
  const response = await apiGet<{ items: FetchSource[] }>("/sources");
  return response.items;
}

export function createSource(input: FetchSourceInput): Promise<FetchSource> {
  return apiPost<FetchSource>("/sources", input);
}

export function updateSource(
  sourceId: string,
  input: Partial<FetchSourceInput>
): Promise<FetchSource> {
  return apiPatch<FetchSource>(`/sources/${encodeURIComponent(sourceId)}`, input);
}

export function deleteSource(sourceId: string): Promise<{ id: string; deleted: boolean }> {
  return apiDelete(`/sources/${encodeURIComponent(sourceId)}`);
}

export function runSource(sourceId: string): Promise<FetchSourceRunResult> {
  return apiPost<FetchSourceRunResult>(`/sources/${encodeURIComponent(sourceId)}/run`);
}

export async function fetchSourceHealth(): Promise<SourceHealthItem[]> {
  const response = await apiGet<{ items: SourceHealthItem[] }>("/source-health");
  return response.items;
}

// ── rules / selection ───────────────────────────────────────────────────────

export async function fetchRules(): Promise<ProxyRule[]> {
  const response = await apiGet<{ items: ProxyRule[] }>("/rules");
  return response.items;
}

export function createRule(input: ProxyRuleInput): Promise<ProxyRule> {
  return apiPost<ProxyRule>("/rules", input);
}

export function updateRule(ruleId: string, input: Partial<ProxyRuleInput>): Promise<ProxyRule> {
  return apiPatch<ProxyRule>(`/rules/${encodeURIComponent(ruleId)}`, input);
}

export function deleteRule(ruleId: string): Promise<{ id: string; deleted: boolean }> {
  return apiDelete(`/rules/${encodeURIComponent(ruleId)}`);
}

export function testRules(input: RuleTestRequest): Promise<RuleTestResult> {
  return apiPost<RuleTestResult>("/rules/test", input);
}

export function fetchSelectionPolicy(): Promise<SelectionPolicy> {
  return apiGet<SelectionPolicy>("/settings/selection");
}

export function updateSelectionPolicy(policy: SelectionPolicy): Promise<SelectionPolicy> {
  return apiPut<SelectionPolicy>("/settings/selection", policy);
}

// ── API keys ────────────────────────────────────────────────────────────────

export async function fetchApiKeys(): Promise<ApiKey[]> {
  const response = await apiGet<{ items: ApiKey[] }>("/api-keys");
  return response.items;
}

export function createApiKey(input: ApiKeyInput): Promise<ApiKeyCreated> {
  return apiPost<ApiKeyCreated>("/api-keys", input);
}

export function updateApiKey(keyId: string, input: Partial<ApiKeyInput>): Promise<ApiKey> {
  return apiPatch<ApiKey>(`/api-keys/${encodeURIComponent(keyId)}`, input);
}

export function deleteApiKey(keyId: string): Promise<{ id: string; deleted: boolean }> {
  return apiDelete(`/api-keys/${encodeURIComponent(keyId)}`);
}

export function rotateSubscriptionToken(keyId: string): Promise<ApiKeySubscriptionToken> {
  return apiPost<ApiKeySubscriptionToken>(
    `/api-keys/${encodeURIComponent(keyId)}/rotate-subscription`
  );
}

export function fetchApiKeyUsage(keyId: string): Promise<ApiKeyUsage> {
  return apiGet<ApiKeyUsage>(`/api-keys/${encodeURIComponent(keyId)}/usage`);
}

// ── geo / validation / logs ─────────────────────────────────────────────────

export function fetchGeoSummary(): Promise<GeoSummary> {
  return apiGet<GeoSummary>("/geo/summary");
}

export function fetchValidationJobs(
  limit: number,
  offset: number
): Promise<PaginatedResponse<ValidationJob>> {
  return apiGet<PaginatedResponse<ValidationJob>>("/validation/jobs", {
    query: { limit, offset }
  });
}

export function startValidation(limit?: number): Promise<ValidationJob> {
  return apiPost<ValidationJob>("/validation/run", undefined, { query: { limit } });
}

export function fetchEvents(
  limit: number,
  offset: number
): Promise<PaginatedResponse<EventLogEntry>> {
  return apiGet<PaginatedResponse<EventLogEntry>>("/events", {
    query: { limit, offset }
  });
}

// ── settings ────────────────────────────────────────────────────────────────

export function fetchDashboardSettings(): Promise<DashboardSettings> {
  return apiGet<DashboardSettings>("/settings");
}

export function updateDashboardSettings(settings: DashboardSettings): Promise<DashboardSettings> {
  return apiPatch<DashboardSettings>("/settings", settings);
}

export function fetchSecuritySettings(): Promise<SecuritySettings> {
  return apiGet<SecuritySettings>("/settings/security");
}

export function updateSecuritySettings(input: SecuritySettingsInput): Promise<SecuritySettings> {
  return apiPut<SecuritySettings>("/settings/security", input);
}

export function fetchCleanupPolicy(): Promise<CleanupSettings> {
  return apiGet<CleanupSettings>("/settings/cleanup");
}

export function updateCleanupPolicy(policy: CleanupSettings): Promise<CleanupSettings> {
  return apiPut<CleanupSettings>("/settings/cleanup", policy);
}

export function runCleanup(): Promise<CleanupRunResult> {
  return apiPost<CleanupRunResult>("/settings/cleanup/run");
}

export function exportConfigText(format: "json" | "yaml"): Promise<string> {
  return apiGetText("/config/export", { query: { format } });
}

export function importConfigText(
  content: string,
  mode: "merge" | "replace"
): Promise<ConfigImportResult> {
  return apiPost<ConfigImportResult>("/config/import", { content, mode });
}
