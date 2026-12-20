import type { TranslationKey } from "./i18n";

export type ProxyPool = "raw" | "checked" | "elite" | "dead" | "cooldown";
export type ProxyScheme = "http" | "https" | "socks4" | "socks5";
export type ProxyAnonymity = "unknown" | "transparent" | "anonymous" | "elite";

export interface ProxyEndpoint {
  id: string;
  scheme: ProxyScheme;
  host: string;
  port: number;
  auth_required?: boolean;
  username?: string | null;
  password?: string | null;
  source: string;
  country?: string | null;
  asn?: string | null;
  anonymity: ProxyAnonymity;
  latency_ms?: number | null;
  success_count: number;
  fail_count: number;
  consecutive_fail_count?: number;
  score: number;
  last_checked_at?: string | null;
  last_success_at?: string | null;
  last_error?: string | null;
  cooldown_until?: string | null;
  status: ProxyPool;
}

export interface DashboardStats {
  pools: Record<ProxyPool, number>;
  total: number;
  average_latency_ms: number | null;
  success_rate: number | null;
  raw: number;
  checked: number;
  elite: number;
  dead: number;
  cooldown: number;
  last_fetch_at?: string | null;
  last_validate_at?: string | null;
  db_status: "ok" | "error" | "unknown";
  scheduler_status: "running" | "stopped" | "unknown";
}

export interface HealthStatus {
  status: "ok" | "error" | "unknown";
  db: "ok" | "error" | "unknown";
  scheduler: "running" | "stopped" | "unknown";
}

export interface OverviewData {
  stats: DashboardStats;
  health: HealthStatus;
}

export interface ProxyListQuery {
  pool?: ProxyPool;
  scheme?: ProxyScheme;
  anonymity?: ProxyAnonymity;
  country?: string;
  source?: string;
  min_score?: number;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface ProxyListResponse {
  items: ProxyEndpoint[];
  total: number;
  limit: number;
  offset: number;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface ProxyFilterOptions {
  countries: string[];
  sources: string[];
}

export interface DeleteProxyResult {
  ok: boolean;
}

export interface GeoCountrySummary {
  country: string;
  total: number;
  elite: number;
  avg_latency_ms: number | null;
}

export interface GeoAsnSummary {
  asn: string;
  total: number;
  elite: number;
  avg_latency_ms: number | null;
}

export interface GeoCoverageSummary {
  total_proxies: number;
  geo_tagged_proxies: number;
  unresolved_proxies: number;
  geo_enabled: boolean;
  geo_file: string;
  geo_file_exists: boolean;
}

export interface GeoSummary {
  coverage: GeoCoverageSummary;
  countries: GeoCountrySummary[];
  asns: GeoAsnSummary[];
}

export interface ProviderSummary {
  name: string;
  enabled: boolean;
  last_fetch_at?: string | null;
  fetched_count: number;
  valid_count: number;
  last_error?: string | null;
}

export type ProxyUrlImportFileType =
  | "auto"
  | "http"
  | "https"
  | "socks4"
  | "socks5"
  | "all"
  | "clash"
  | "v2ray";
export type ProxyUrlImportDetectedFormat =
  | "plain_text"
  | "clash_yaml"
  | "v2ray_uri_list"
  | "base64_uri_list";
export type ProxyUrlImportConnectionMode = "direct" | "core_adapter";

export interface ProxyUrlImportResult {
  source: string;
  file_type: ProxyUrlImportFileType;
  detected_format: ProxyUrlImportDetectedFormat;
  fetched_count: number;
  valid_count: number;
  stored_count: number;
  duplicate_count: number;
  invalid_count: number;
  direct_supported_count: number;
  adapter_required_count: number;
  unsupported_count: number;
  detected_protocols: string[];
  supported_connection_modes: ProxyUrlImportConnectionMode[];
}

export interface ValidationJob {
  id: string;
  started_at: string;
  finished_at?: string | null;
  checked_count: number;
  success_count: number;
  fail_count: number;
  timeout_count: number;
  status: "running" | "finished" | "failed";
}

export interface EventLogEntry {
  id: string;
  type: string;
  level: "info" | "warning" | "error";
  message: string;
  created_at: string;
}

export interface SafeNetworkingSettings {
  authorized_targets_only: boolean;
  block_private_networks: boolean;
  mask_proxy_credentials: boolean;
}

export interface DashboardSettings {
  fetch_interval_seconds: number;
  validate_interval_seconds: number;
  validate_timeout_seconds: number;
  validate_concurrency: number;
  min_elite_score: number;
  cooldown_seconds: number;
  safe_networking: SafeNetworkingSettings;
}

export interface AuthSessionStatus {
  authenticated: boolean;
  username?: string | null;
  expires_at?: string | null;
  auth_method?: "session" | "basic" | "api_key" | null;
  setup_required: boolean;
  turnstile_enabled: boolean;
  turnstile_site_key?: string | null;
}

export type FetchSourceType = "url_list" | "clash" | "static";
export type FetchSourceFileType = "all" | "http" | "https" | "socks4" | "socks5";

export interface FetchSource {
  id: string;
  name: string;
  type: FetchSourceType;
  enabled: boolean;
  urls: string[];
  file_type: FetchSourceFileType;
  proxies: string[];
  created_at: string;
  updated_at: string;
}

export interface FetchSourceInput {
  name: string;
  type: FetchSourceType;
  enabled: boolean;
  urls: string[];
  file_type: FetchSourceFileType;
  proxies: string[];
}

export interface FetchSourceRunResult {
  source_id: string;
  name: string;
  fetched_count: number;
  stored_count: number;
  new_count: number;
  fetched_at: string;
  error?: string | null;
}

export type RuleAction = "allow" | "deny";

export interface ProxyRule {
  id: string;
  name: string;
  enabled: boolean;
  action: RuleAction;
  priority: number;
  schemes: ProxyScheme[];
  countries: string[];
  asns: string[];
  anonymity: ProxyAnonymity[];
  sources: string[];
  host_pattern: string | null;
  min_score: number | null;
  max_latency_ms: number | null;
  active_from: string | null;
  active_to: string | null;
  weekdays: number[];
  created_at: string;
  updated_at: string;
}

export interface ProxyRuleInput {
  name: string;
  enabled: boolean;
  action: RuleAction;
  priority: number;
  schemes: ProxyScheme[];
  countries: string[];
  asns: string[];
  anonymity: ProxyAnonymity[];
  sources: string[];
  host_pattern: string | null;
  min_score: number | null;
  max_latency_ms: number | null;
  active_from: string | null;
  active_to: string | null;
  weekdays: number[];
}

export interface SelectionPolicy {
  source_weights: Record<string, number>;
}

export interface RuleTestRequest {
  limit?: number;
  scheme?: ProxyScheme | null;
  country?: string | null;
}

export interface RuleTestRuleHit {
  rule_id: string;
  name: string;
  priority: number;
  action: RuleAction;
  active_now: boolean;
  hits: number;
  condition_matches: number;
}

export interface RuleTestSample {
  proxy_id: string;
  source: string;
  scheme: ProxyScheme;
  country?: string | null;
  asn?: string | null;
  score: number;
  allowed: boolean;
  rule_id?: string | null;
  rule_name?: string | null;
}

export interface RuleTestResult {
  evaluated: number;
  allowed: number;
  denied: number;
  active_rules: number;
  selected_proxy_id?: string | null;
  rule_hits: RuleTestRuleHit[];
  sample: RuleTestSample[];
}

export interface SourceHealthItem {
  name: string;
  origin: "dynamic" | "configured";
  enabled: boolean;
  source_id?: string | null;
  total_proxies: number;
  validated_proxies: number;
  elite_proxies: number;
  raw_proxies: number;
  cooldown_proxies: number;
  dead_proxies: number;
  avg_latency_ms: number | null;
  attempt_success_rate: number | null;
  fetch_runs: number;
  fetch_failures: number;
  consecutive_failures: number;
  last_fetch_at: string | null;
  last_fetch_count: number | null;
  last_error: string | null;
  validation_attempts: number;
  validation_successes: number;
  validation_success_rate: number | null;
  auto_disabled_at: string | null;
  auto_disabled_reason: string | null;
}

export type SubscriptionFormat = "clash" | "v2ray" | "text";

export type SubscriptionAnonymity = "elite" | "anonymous";

export interface ApiKey {
  id: string;
  name: string;
  enabled: boolean;
  allowed_schemes: ProxyScheme[];
  allowed_countries: string[];
  rate_limit_per_minute: number;
  daily_quota: number;
  subscription_limit: number;
  subscription_anonymities: SubscriptionAnonymity[];
  subscription_max_age_seconds: number;
  key_prefix: string;
  subscription_token_prefix: string | null;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
  request_count: number;
  subscription_last_used_at: string | null;
  subscription_request_count: number;
  today_requests: number;
}

export interface ApiKeyInput {
  name: string;
  enabled?: boolean;
  allowed_schemes?: ProxyScheme[];
  allowed_countries?: string[];
  rate_limit_per_minute?: number;
  daily_quota?: number;
  subscription_limit?: number;
  subscription_anonymities?: SubscriptionAnonymity[];
  subscription_max_age_seconds?: number;
}

export interface ApiKeyCreated extends ApiKey {
  key: string;
  subscription_token: string;
}

export interface ApiKeySubscriptionToken {
  id: string;
  subscription_token: string;
}

export interface ApiKeyUsageDay {
  day: string;
  requests: number;
  subscription_requests: number;
}

export interface ApiKeyUsage {
  id: string;
  name: string;
  request_count: number;
  subscription_request_count: number;
  today_requests: number;
  last_used_at: string | null;
  subscription_last_used_at: string | null;
  days: ApiKeyUsageDay[];
}

export interface CleanupSettings {
  enabled: boolean;
  source_retention_limit: number;
  low_score_threshold: number;
  low_score_max_age_seconds: number;
  stale_raw_max_age_seconds: number;
  dedupe_endpoints: boolean;
}

export interface CleanupRunResult {
  enabled: boolean;
  removed_over_limit: number;
  removed_low_score: number;
  removed_stale_raw: number;
  removed_duplicates: number;
  total_removed: number;
}

export interface ConfigImportResult {
  mode: "merge" | "replace";
  sources_created: number;
  sources_updated: number;
  rules_created: number;
  rules_updated: number;
  selection_updated: boolean;
  cleanup_updated: boolean;
}

export interface SecuritySettings {
  username: string | null;
  auth_source: "env" | "runtime" | "none";
  configured: boolean;
  turnstile_enabled: boolean;
}

export interface SecuritySettingsInput {
  current_password: string;
  username?: string | null;
  password?: string | null;
}

export type DashboardRoute =
  | "overview"
  | "proxies"
  | "providers"
  | "rules"
  | "apikeys"
  | "geo"
  | "validation"
  | "logs"
  | "settings"
  | "doc";

export interface NavigationItem {
  route: DashboardRoute;
  labelKey: TranslationKey;
}
