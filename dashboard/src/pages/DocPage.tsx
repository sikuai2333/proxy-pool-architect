import { Card, Space, Table, Tag, Typography } from "antd";

import { PageHeader } from "../components/PageHeader";
import { useI18n } from "../i18n";

interface EndpointRow {
  method: string;
  path: string;
  auth: string;
  descriptionZh: string;
  descriptionEn: string;
}

const ENDPOINTS: EndpointRow[] = [
  { method: "GET", path: "/api/health", auth: "public", descriptionZh: "最小健康检查，仅返回 status", descriptionEn: "Minimal liveness check returning only status" },
  { method: "GET", path: "/api/stats", auth: "admin", descriptionZh: "代理池统计、最近抓取/验证时间", descriptionEn: "Pool counts, last fetch/validation timestamps" },
  { method: "GET", path: "/api/proxy", auth: "admin / API key", descriptionZh: "按评分返回一个可用代理，支持 format=text", descriptionEn: "Return one selectable proxy (supports format=text)" },
  { method: "GET", path: "/api/proxy/list", auth: "admin / API key", descriptionZh: "分页查询代理，支持池/协议/国家/来源/关键字", descriptionEn: "Paginated proxy listing with filters" },
  { method: "GET", path: "/api/proxy/options", auth: "admin", descriptionZh: "可筛选的国家与来源列表", descriptionEn: "Distinct countries and sources for filters" },
  { method: "GET", path: "/api/proxy/{id}", auth: "admin", descriptionZh: "代理详情（凭据已脱敏）", descriptionEn: "Proxy details (credentials masked)" },
  { method: "DELETE", path: "/api/proxy/{id}", auth: "admin", descriptionZh: "删除代理", descriptionEn: "Delete a proxy" },
  { method: "POST", path: "/api/proxy/report", auth: "admin", descriptionZh: "上报代理成功/失败结果", descriptionEn: "Report proxy success/failure" },
  { method: "GET", path: "/api/providers", auth: "admin", descriptionZh: "配置来源与抓取状态", descriptionEn: "Configured providers and fetch state" },
  { method: "POST", path: "/api/providers/import-url", auth: "admin", descriptionZh: "从 URL 导入代理列表/订阅", descriptionEn: "Import proxies from a URL or subscription" },
  { method: "GET/POST", path: "/api/sources", auth: "admin", descriptionZh: "后台抓取源列表与新增", descriptionEn: "List/create dashboard fetch sources" },
  { method: "PATCH/DELETE", path: "/api/sources/{id}", auth: "admin", descriptionZh: "修改/删除抓取源", descriptionEn: "Update/delete a fetch source" },
  { method: "POST", path: "/api/sources/{id}/run", auth: "admin", descriptionZh: "立即执行一次抓取", descriptionEn: "Run a fetch source immediately" },
  { method: "GET", path: "/api/source-health", auth: "admin", descriptionZh: "来源健康度与自动停用状态", descriptionEn: "Source health and auto-disable state" },
  { method: "GET/POST", path: "/api/rules", auth: "admin", descriptionZh: "选择规则列表与新增", descriptionEn: "List/create selection rules" },
  { method: "PATCH/DELETE", path: "/api/rules/{id}", auth: "admin", descriptionZh: "修改/删除规则", descriptionEn: "Update/delete a rule" },
  { method: "POST", path: "/api/rules/test", auth: "admin", descriptionZh: "规则测试器（不实际分配代理）", descriptionEn: "Rule tester without serving a proxy" },
  { method: "GET/PUT", path: "/api/settings/selection", auth: "admin", descriptionZh: "来源权重（-50..50）", descriptionEn: "Per-source selection weights" },
  { method: "GET", path: "/api/api-keys", auth: "admin", descriptionZh: "下游 API Key 列表（不含明文）", descriptionEn: "List downstream API keys (no plaintext)" },
  { method: "POST", path: "/api/api-keys", auth: "admin", descriptionZh: "创建 API Key，返回一次性明文与订阅令牌", descriptionEn: "Create API key; plaintext and subscription token returned once" },
  { method: "GET", path: "/api/subscription/{token}/clash|v2ray|text", auth: "token", descriptionZh: "导出高匿代理订阅", descriptionEn: "Export validated elite proxies as a subscription" },
  { method: "GET/PATCH", path: "/api/settings", auth: "admin", descriptionZh: "读取/更新验证与调度设置", descriptionEn: "Read/update validation and scheduler settings" },
  { method: "GET/PUT", path: "/api/settings/security", auth: "admin", descriptionZh: "查看/修改管理员凭据（需当前密码）", descriptionEn: "View/update admin credentials (requires current password)" },
  { method: "GET/PUT", path: "/api/settings/cleanup", auth: "admin", descriptionZh: "查看/更新清理策略", descriptionEn: "Read/update cleanup policy" },
  { method: "POST", path: "/api/settings/cleanup/run", auth: "admin", descriptionZh: "立即执行清理", descriptionEn: "Run cleanup now" },
  { method: "GET", path: "/api/config/export?format=json|yaml", auth: "admin", descriptionZh: "导出抓取源、规则、权重与清理策略", descriptionEn: "Export sources, rules, selection weights, cleanup policy" },
  { method: "POST", path: "/api/config/import", auth: "admin", descriptionZh: "导入配置（merge/replace）", descriptionEn: "Import config (merge/replace)" },
  { method: "GET", path: "/api/geo/summary", auth: "admin", descriptionZh: "GeoIP 覆盖与国家/ASN 分布", descriptionEn: "GeoIP coverage and country/ASN breakdown" },
  { method: "GET", path: "/api/validation/jobs", auth: "admin", descriptionZh: "验证任务历史", descriptionEn: "Validation job history" },
  { method: "POST", path: "/api/validation/run", auth: "admin", descriptionZh: "手动触发一次验证", descriptionEn: "Trigger a validation run" },
  { method: "GET", path: "/api/events", auth: "admin", descriptionZh: "运行事件日志", descriptionEn: "Runtime event log" },
  { method: "GET", path: "/api/metrics", auth: "admin", descriptionZh: "Prometheus 指标", descriptionEn: "Prometheus metrics" }
];

export function DocPage() {
  const { t, language } = useI18n();

  return (
    <div className="app-section-stack">
      <PageHeader title={t("doc.title")} description={t("doc.description")} />

      <Card size="small">
        <Space direction="vertical" size={12} style={{ width: "100%" }}>
          <Typography.Paragraph style={{ marginBottom: 0 }}>{t("doc.authIntro")}</Typography.Paragraph>
          <pre className="app-code-block">{`# Admin session cookie (set by the login page)
curl -c cookies.txt -X POST http://<host>:8000/api/auth/login \\
  -H "Content-Type: application/json" \\
  -d '{"username":"admin","password":"...","turnstile_token":"..."}'
curl -b cookies.txt http://<host>:8000/api/stats

# Downstream API key (admin console → API keys)
curl -H "X-API-Key: pp_..." "http://<host>:8000/api/proxy?format=text"`}</pre>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {t("doc.turnstileNote")}
          </Typography.Paragraph>
        </Space>
      </Card>

      <Card size="small" styles={{ body: { padding: 0 } }}>
        <Table<EndpointRow>
          rowKey={(row) => `${row.method}-${row.path}`}
          size="small"
          pagination={false}
          dataSource={ENDPOINTS}
          scroll={{ x: 860 }}
          columns={[
            {
              title: t("doc.method"),
              dataIndex: "method",
              key: "method",
              width: 150,
              render: (value: string) => <Tag color="blue">{value}</Tag>
            },
            {
              title: t("doc.path"),
              dataIndex: "path",
              key: "path",
              width: 320,
              render: (value: string) => <span className="app-mono">{value}</span>
            },
            {
              title: t("doc.auth"),
              dataIndex: "auth",
              key: "auth",
              width: 140,
              render: (value: string) => <Tag>{value}</Tag>
            },
            {
              title: t("doc.summary"),
              key: "summary",
              render: (_, row) => (language === "zh-CN" ? row.descriptionZh : row.descriptionEn)
            }
          ]}
        />
      </Card>
    </div>
  );
}
