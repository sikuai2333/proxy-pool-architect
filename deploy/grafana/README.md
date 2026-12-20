# Grafana dashboard for ProxyPool Architect

`proxy-pool-dashboard.json` is a ready-to-import Grafana dashboard for the
Prometheus metrics exposed at `GET /api/metrics`.

## 1. Scrape the metrics

`/api/metrics` always requires admin HTTP Basic authentication. Use an admin
account, for example with `deploy/grafana/prometheus.yml.example`:

```yaml
scrape_configs:
  - job_name: proxy-pool
    scrape_interval: 60s
    metrics_path: /api/metrics
    basic_auth:
      username: admin
      password_file: /etc/prometheus/proxy-pool-password
    static_configs:
      - targets: ["proxy-pool:8000"]   # or host:8000
```

Do not expose `/api/metrics` publicly without authentication: it reveals source
names and pool sizes. Use a dedicated read-only scrape account or keep the admin
credentials in a protected `password_file`.

## 2. Import the dashboard

In Grafana: **Dashboards → New → Import → Upload dashboard JSON file**, select
`proxy-pool-dashboard.json`, and pick your Prometheus data source when asked
(the file uses the `${DS_PROMETHEUS}` import variable).

For provisioning, copy the JSON into your dashboards folder and replace the
`${DS_PROMETHEUS}` data source uid in every panel with the uid of your
provisioned Prometheus data source (or add a `__inputs` substitution step).

## Panels

| Panel | PromQL |
|---|---|
| Total / elite / checked proxies | `proxy_pool_total_proxies`, `proxy_pool_proxies{pool="elite"}`, `proxy_pool_proxies{pool="checked"}` |
| Overall success rate & latency | `proxy_pool_success_rate`, `proxy_pool_average_latency_ms` |
| Proxies per pool / per source | `proxy_pool_proxies`, `proxy_pool_source_proxies` |
| Source valid rate & latency | `proxy_pool_source_valid_rate`, `proxy_pool_source_average_latency_ms`, `proxy_pool_source_attempt_success_rate` |
| Source failures / auto-disable | `proxy_pool_source_fetch_failures`, `proxy_pool_source_consecutive_failures`, `proxy_pool_source_auto_disabled` |
| Last validation job | `proxy_pool_validation_last_checked`, `proxy_pool_validation_last_success`, `proxy_pool_validation_last_fail`, `proxy_pool_validation_last_timeout`, `proxy_pool_validation_last_run_timestamp_seconds` |
| API key usage | `proxy_pool_api_key_requests_total`, `proxy_pool_api_key_today_requests`, `proxy_pool_subscription_requests_total` |
