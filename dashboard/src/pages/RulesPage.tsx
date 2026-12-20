import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined, ThunderboltOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useEffect, useState } from "react";

import {
  createRule,
  deleteRule,
  fetchRules,
  fetchSelectionPolicy,
  testRules,
  updateRule,
  updateSelectionPolicy
} from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { StatusTag } from "../components/StatusTag";
import { useI18n, type TranslationKey } from "../i18n";
import type {
  ProxyAnonymity,
  ProxyRule,
  ProxyRuleInput,
  ProxyScheme,
  RuleAction,
  RuleTestResult
} from "../types";

const SCHEMES: ProxyScheme[] = ["http", "https", "socks4", "socks5"];
const ANONYMITY: ProxyAnonymity[] = ["elite", "anonymous", "transparent", "unknown"];
const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6] as const;

interface RuleFormValues {
  name: string;
  enabled: boolean;
  action: RuleAction;
  priority: number;
  schemes: ProxyScheme[];
  countriesText: string;
  asnsText: string;
  anonymity: ProxyAnonymity[];
  sourcesText: string;
  host_pattern: string;
  min_score: number | null;
  max_latency_ms: number | null;
  weekdays: number[];
  active_from: string;
  active_to: string;
}

function splitComma(value: string | undefined): string[] {
  return (value ?? "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function ruleToFormValues(rule: ProxyRule): RuleFormValues {
  return {
    name: rule.name,
    enabled: rule.enabled,
    action: rule.action,
    priority: rule.priority,
    schemes: rule.schemes,
    countriesText: rule.countries.join(", "),
    asnsText: rule.asns.join(", "),
    anonymity: rule.anonymity,
    sourcesText: rule.sources.join(", "),
    host_pattern: rule.host_pattern ?? "",
    min_score: rule.min_score,
    max_latency_ms: rule.max_latency_ms,
    weekdays: rule.weekdays,
    active_from: rule.active_from ?? "",
    active_to: rule.active_to ?? ""
  };
}

function formValuesToRule(values: RuleFormValues): ProxyRuleInput {
  return {
    name: values.name.trim(),
    enabled: values.enabled,
    action: values.action,
    priority: values.priority ?? 0,
    schemes: values.schemes ?? [],
    countries: splitComma(values.countriesText).map((code) => code.toUpperCase()),
    asns: splitComma(values.asnsText).map((code) => code.toUpperCase()),
    anonymity: values.anonymity ?? [],
    sources: splitComma(values.sourcesText),
    host_pattern: values.host_pattern?.trim() || null,
    min_score: values.min_score ?? null,
    max_latency_ms: values.max_latency_ms ?? null,
    active_from: values.active_from?.trim() || null,
    active_to: values.active_to?.trim() || null,
    weekdays: values.weekdays ?? []
  };
}

const EMPTY_RULE_FORM: RuleFormValues = {
  name: "",
  enabled: true,
  action: "deny",
  priority: 0,
  schemes: [],
  countriesText: "",
  asnsText: "",
  anonymity: [],
  sourcesText: "",
  host_pattern: "",
  min_score: null,
  max_latency_ms: null,
  weekdays: [],
  active_from: "",
  active_to: ""
};

function describeRule(rule: ProxyRule, t: (key: TranslationKey, values?: Record<string, string | number>) => string): string {
  const parts: string[] = [];
  if (rule.schemes.length) parts.push(`${t("rules.schemes")}: ${rule.schemes.join(", ")}`);
  if (rule.countries.length) parts.push(`${t("rules.countries")}: ${rule.countries.join(", ")}`);
  if (rule.asns.length) parts.push(`${t("rules.asns")}: ${rule.asns.join(", ")}`);
  if (rule.anonymity.length) parts.push(`${t("rules.anonymity")}: ${rule.anonymity.join(", ")}`);
  if (rule.sources.length) parts.push(`${t("rules.sources")}: ${rule.sources.join(", ")}`);
  if (rule.host_pattern) parts.push(`${t("rules.hostPattern")}: /${rule.host_pattern}/`);
  if (rule.min_score !== null) parts.push(`${t("rules.minScore")}: ≥ ${rule.min_score}`);
  if (rule.max_latency_ms !== null) parts.push(`${t("rules.maxLatency")}: ≤ ${rule.max_latency_ms} ms`);
  if (rule.active_from && rule.active_to) parts.push(`${t("rules.activeWindow")}: ${rule.active_from}-${rule.active_to} UTC`);
  if (rule.weekdays.length) {
    parts.push(`${t("rules.weekdays")}: ${rule.weekdays.map((day) => t(`weekday.${day}` as TranslationKey)).join(", ")}`);
  }
  return parts.length ? parts.join(" · ") : t("rules.any");
}

function RulesTab() {
  const { t } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ProxyRule | null>(null);
  const [form] = Form.useForm<RuleFormValues>();
  const query = useQuery({ queryKey: ["rules"], queryFn: fetchRules });

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: ["rules"] });
    void queryClient.invalidateQueries({ queryKey: ["stats"] });
  }

  const saveMutation = useMutation({
    mutationFn: (values: RuleFormValues) => {
      const payload = formValuesToRule(values);
      return editing ? updateRule(editing.id, payload) : createRule(payload);
    },
    onSuccess: () => {
      void message.success(editing ? t("rules.updated") : t("rules.created"));
      setModalOpen(false);
      setEditing(null);
      invalidate();
    }
  });

  const toggleMutation = useMutation({
    mutationFn: (rule: ProxyRule) => updateRule(rule.id, { enabled: !rule.enabled }),
    onSuccess: () => invalidate(),
    onError: (error) => void message.error(error instanceof Error ? error.message : t("rules.updateError"))
  });

  const deleteMutation = useMutation({
    mutationFn: deleteRule,
    onSuccess: () => {
      void message.success(t("rules.deleted"));
      invalidate();
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("rules.deleteError"))
  });

  function openCreate() {
    saveMutation.reset();
    setEditing(null);
    form.setFieldsValue(EMPTY_RULE_FORM);
    setModalOpen(true);
  }

  function openEdit(rule: ProxyRule) {
    saveMutation.reset();
    setEditing(rule);
    form.setFieldsValue(ruleToFormValues(rule));
    setModalOpen(true);
  }

  const columns: ColumnsType<ProxyRule> = [
    {
      title: t("rules.name"),
      dataIndex: "name",
      key: "name",
      width: 180,
      render: (value: string) => <strong>{value}</strong>
    },
    {
      title: t("rules.action"),
      dataIndex: "action",
      key: "action",
      width: 100,
      render: (action: RuleAction) => (
        <StatusTag tone={action === "allow" ? "success" : "error"}>
          {action === "allow" ? t("rules.allow") : t("rules.deny")}
        </StatusTag>
      )
    },
    { title: t("rules.priority"), dataIndex: "priority", key: "priority", width: 90 },
    {
      title: t("rules.conditions"),
      key: "conditions",
      render: (_, rule) => <span className="app-muted">{describeRule(rule, t)}</span>
    },
    {
      title: t("rules.enabled"),
      dataIndex: "enabled",
      key: "enabled",
      width: 90,
      render: (enabled: boolean, rule) => (
        <Switch
          size="small"
          checked={enabled}
          loading={toggleMutation.isPending && toggleMutation.variables?.id === rule.id}
          onChange={() => toggleMutation.mutate(rule)}
        />
      )
    },
    {
      title: t("common.actions"),
      key: "actions",
      width: 150,
      fixed: "right",
      render: (_, rule) => (
        <Space size={4}>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => openEdit(rule)}>
            {t("common.edit")}
          </Button>
          <Popconfirm
            title={t("rules.deleteConfirm", { name: rule.name })}
            okButtonProps={{ danger: true }}
            onConfirm={() => deleteMutation.mutate(rule.id)}
          >
            <Button type="link" danger size="small" icon={<DeleteOutlined />}>
              {t("common.delete")}
            </Button>
          </Popconfirm>
        </Space>
      )
    }
  ];

  return (
    <>
      <div className="app-toolbar">
        <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
          {t("rules.add")}
        </Button>
        <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
          {t("common.refresh")}
        </Button>
        <Typography.Text type="secondary">{t("rules.description")}</Typography.Text>
      </div>
      {query.isError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={t("rules.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}
      <Table<ProxyRule>
        rowKey="id"
        size="middle"
        loading={query.isLoading}
        columns={columns}
        dataSource={query.data ?? []}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        locale={{ emptyText: t("rules.empty") }}
        scroll={{ x: 960 }}
      />

      <Modal
        open={modalOpen}
        title={editing ? t("rules.editTitle") : t("rules.add")}
        okText={t("common.save")}
        confirmLoading={saveMutation.isPending}
        onCancel={() => setModalOpen(false)}
        onOk={() => {
          void form.validateFields().then((values) => saveMutation.mutate(values));
        }}
        forceRender
        width={720}
      >
        <Form form={form} layout="vertical">
          <Space size={12} wrap style={{ width: "100%" }}>
            <Form.Item
              name="name"
              label={t("rules.name")}
              rules={[{ required: true, message: t("rules.nameRequired") }]}
              style={{ minWidth: 240 }}
            >
              <Input placeholder={t("rules.namePlaceholder")} />
            </Form.Item>
            <Form.Item name="action" label={t("rules.action")}>
              <Select
                style={{ width: 140 }}
                options={[
                  { value: "deny", label: t("rules.deny") },
                  { value: "allow", label: t("rules.allow") }
                ]}
              />
            </Form.Item>
            <Form.Item name="priority" label={t("rules.priority")}>
              <InputNumber min={-1000} max={1000} />
            </Form.Item>
            <Form.Item name="enabled" label={t("rules.enabled")} valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>

          <Form.Item name="schemes" label={t("rules.schemes")}>
            <Checkbox.Group options={SCHEMES} />
          </Form.Item>
          <Form.Item name="anonymity" label={t("rules.anonymity")}>
            <Checkbox.Group options={ANONYMITY} />
          </Form.Item>
          <Form.Item name="weekdays" label={t("rules.weekdays")}>
            <Checkbox.Group
              options={WEEKDAYS.map((day) => ({
                value: day,
                label: t(`weekday.${day}` as TranslationKey)
              }))}
            />
          </Form.Item>

          <Space size={12} wrap style={{ width: "100%" }}>
            <Form.Item name="countriesText" label={t("rules.countries")} style={{ minWidth: 200 }}>
              <Input placeholder={t("rules.countriesPlaceholder")} />
            </Form.Item>
            <Form.Item name="asnsText" label={t("rules.asns")} style={{ minWidth: 200 }}>
              <Input placeholder={t("rules.asnsPlaceholder")} />
            </Form.Item>
            <Form.Item name="sourcesText" label={t("rules.sources")} style={{ minWidth: 200 }}>
              <Input placeholder={t("rules.sourcesPlaceholder")} />
            </Form.Item>
            <Form.Item name="host_pattern" label={t("rules.hostPattern")} style={{ minWidth: 200 }}>
              <Input placeholder={t("rules.hostPatternPlaceholder")} />
            </Form.Item>
          </Space>

          <Space size={12} wrap style={{ width: "100%" }}>
            <Form.Item name="min_score" label={t("rules.minScore")}>
              <InputNumber min={0} max={100} style={{ width: 130 }} />
            </Form.Item>
            <Form.Item name="max_latency_ms" label={t("rules.maxLatency")}>
              <InputNumber min={0} style={{ width: 150 }} />
            </Form.Item>
            <Form.Item name="active_from" label={t("rules.activeFrom")}>
              <Input placeholder="09:00" style={{ width: 120 }} />
            </Form.Item>
            <Form.Item name="active_to" label={t("rules.activeTo")}>
              <Input placeholder="18:00" style={{ width: 120 }} />
            </Form.Item>
          </Space>

          {saveMutation.isError ? (
            <Alert
              type="error"
              showIcon
              message={saveMutation.error instanceof Error ? saveMutation.error.message : t("rules.saveError")}
            />
          ) : null}
        </Form>
      </Modal>
    </>
  );
}

function TesterTab() {
  const { t, formatNumber } = useI18n();
  const [scheme, setScheme] = useState<ProxyScheme | "">("");
  const [country, setCountry] = useState("");
  const [result, setResult] = useState<RuleTestResult | null>(null);
  const mutation = useMutation({
    mutationFn: testRules,
    onSuccess: (data) => setResult(data)
  });

  return (
    <>
      <div className="app-toolbar">
        <Select
          allowClear
          placeholder={t("rules.schemes")}
          style={{ width: 150 }}
          value={scheme || undefined}
          options={SCHEMES.map((item) => ({ value: item, label: item }))}
          onChange={(value) => {
            setScheme(value ?? "");
            mutation.reset();
          }}
        />
        <Input
          allowClear
          maxLength={3}
          placeholder={t("tester.countryPlaceholder")}
          style={{ width: 150 }}
          value={country}
          onChange={(event) => {
            setCountry(event.target.value);
            mutation.reset();
          }}
        />
        <Button
          type="primary"
          icon={<ThunderboltOutlined />}
          loading={mutation.isPending}
          onClick={() =>
            mutation.mutate({
              limit: 500,
              scheme: scheme || null,
              country: country.trim() ? country.trim().toUpperCase() : null
            })
          }
        >
          {t("tester.run")}
        </Button>
        <Typography.Text type="secondary">{t("tester.description")}</Typography.Text>
      </div>

      {mutation.isError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={mutation.error instanceof Error ? mutation.error.message : t("tester.error")}
        />
      ) : null}

      {result ? (
        <Space direction="vertical" size={16} style={{ width: "100%" }}>
          <div className="app-inline-actions" style={{ gap: 24 }}>
            <Statistic title={t("tester.evaluated")} value={formatNumber(result.evaluated)} />
            <Statistic title={t("tester.allowed")} value={formatNumber(result.allowed)} />
            <Statistic title={t("tester.denied")} value={formatNumber(result.denied)} />
            <Statistic title={t("tester.activeRules")} value={formatNumber(result.active_rules)} />
            <Statistic title={t("tester.selected")} value={result.selected_proxy_id ?? t("tester.none")} />
          </div>

          <Table
            rowKey="rule_id"
            size="small"
            pagination={false}
            dataSource={result.rule_hits}
            locale={{ emptyText: t("tester.noRules") }}
            columns={[
              { title: t("tester.rule"), dataIndex: "name", key: "name" },
              { title: t("rules.priority"), dataIndex: "priority", key: "priority", width: 90 },
              {
                title: t("rules.action"),
                dataIndex: "action",
                key: "action",
                width: 90,
                render: (action: RuleAction) => (
                  <Tag color={action === "allow" ? "success" : "error"}>
                    {action === "allow" ? t("rules.allow") : t("rules.deny")}
                  </Tag>
                )
              },
              {
                title: t("tester.activeNow"),
                dataIndex: "active_now",
                key: "active_now",
                width: 100,
                render: (value: boolean) => (value ? t("common.yes") : t("common.no"))
              },
              { title: t("tester.hits"), dataIndex: "hits", key: "hits", width: 110 },
              { title: t("tester.conditionMatches"), dataIndex: "condition_matches", key: "condition_matches", width: 140 }
            ]}
          />

          <Table
            rowKey="proxy_id"
            size="small"
            pagination={false}
            dataSource={result.sample}
            locale={{ emptyText: t("tester.noSample") }}
            scroll={{ x: 720 }}
            columns={[
              {
                title: t("proxies.address"),
                dataIndex: "proxy_id",
                key: "proxy_id",
                render: (value: string) => <span className="app-mono">{value}</span>
              },
              { title: t("proxies.source"), dataIndex: "source", key: "source" },
              { title: t("proxies.country"), dataIndex: "country", key: "country", render: (v: string | null) => v ?? "—" },
              { title: "ASN", dataIndex: "asn", key: "asn", render: (v: string | null) => v ?? "—" },
              { title: t("proxies.score"), dataIndex: "score", key: "score" },
              {
                title: t("tester.decision"),
                dataIndex: "allowed",
                key: "allowed",
                render: (allowed: boolean) => (
                  <Tag color={allowed ? "success" : "error"}>
                    {allowed ? t("tester.allowed") : t("tester.denied")}
                  </Tag>
                )
              },
              {
                title: t("tester.decisiveRule"),
                dataIndex: "rule_name",
                key: "rule_name",
                render: (value: string | null | undefined) => value ?? t("tester.defaultAllow")
              }
            ]}
          />
        </Space>
      ) : (
        <Typography.Paragraph type="secondary">{t("tester.hint")}</Typography.Paragraph>
      )}
    </>
  );
}

interface WeightRow {
  key: number;
  source: string;
  weight: number | null;
}

function WeightsTab() {
  const { t } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [rows, setRows] = useState<WeightRow[]>([]);
  const [nextKey, setNextKey] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const query = useQuery({ queryKey: ["selection"], queryFn: fetchSelectionPolicy });

  useEffect(() => {
    if (query.data) {
      const entries = Object.entries(query.data.source_weights);
      setRows(entries.map(([source, weight], index) => ({ key: index + 1, source, weight })));
      setNextKey(entries.length + 1);
    }
  }, [query.data]);

  const saveMutation = useMutation({
    mutationFn: updateSelectionPolicy,
    onSuccess: () => {
      void message.success(t("weights.saved"));
      void queryClient.invalidateQueries({ queryKey: ["selection"] });
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
    },
    onError: (err) => setError(err instanceof Error ? err.message : t("weights.saveError"))
  });

  function save() {
    setError(null);
    const weights: Record<string, number> = {};
    for (const row of rows) {
      const source = row.source.trim();
      if (!source) {
        continue;
      }
      if (row.weight === null || row.weight < -50 || row.weight > 50) {
        setError(t("weights.invalid"));
        return;
      }
      weights[source] = Math.round(row.weight);
    }
    saveMutation.mutate({ source_weights: weights });
  }

  return (
    <>
      <div className="app-toolbar">
        <Button
          onClick={() => {
            setRows([...rows, { key: nextKey, source: "", weight: 0 }]);
            setNextKey(nextKey + 1);
          }}
        >
          {t("weights.add")}
        </Button>
        <Button type="primary" loading={saveMutation.isPending} onClick={save}>
          {t("common.save")}
        </Button>
        <Typography.Text type="secondary">{t("weights.description")}</Typography.Text>
      </div>

      {error ? <Alert type="error" showIcon style={{ marginBottom: 12 }} message={error} /> : null}
      {query.isError ? (
        <Alert type="error" showIcon message={t("weights.loadError")} />
      ) : (
        <Table<WeightRow>
          rowKey="key"
          size="small"
          loading={query.isLoading}
          pagination={false}
          dataSource={rows}
          locale={{ emptyText: t("weights.empty") }}
          columns={[
            {
              title: t("weights.source"),
              dataIndex: "source",
              key: "source",
              render: (value: string, row) => (
                <Input
                  placeholder={t("weights.sourcePlaceholder")}
                  value={value}
                  onChange={(event) =>
                    setRows(rows.map((item) => (item.key === row.key ? { ...item, source: event.target.value } : item)))
                  }
                />
              )
            },
            {
              title: t("weights.weight"),
              dataIndex: "weight",
              key: "weight",
              width: 180,
              render: (value: number | null, row) => (
                <InputNumber
                  min={-50}
                  max={50}
                  value={value}
                  onChange={(next) =>
                    setRows(rows.map((item) => (item.key === row.key ? { ...item, weight: next } : item)))
                  }
                />
              )
            },
            {
              title: t("common.actions"),
              key: "actions",
              width: 100,
              render: (_, row) => (
                <Button danger size="small" onClick={() => setRows(rows.filter((item) => item.key !== row.key))}>
                  {t("common.delete")}
                </Button>
              )
            }
          ]}
        />
      )}
      <Typography.Paragraph type="secondary" style={{ marginTop: 12, marginBottom: 0 }}>
        {t("weights.hint")}
      </Typography.Paragraph>
    </>
  );
}

export function RulesPage() {
  const { t } = useI18n();
  return (
    <div className="app-section-stack">
      <PageHeader title={t("rules.title")} description={t("rules.pageDescription")} />
      <Card size="small">
        <Tabs
          items={[
            { key: "rules", label: t("rules.tabRules"), children: <RulesTab /> },
            { key: "tester", label: t("rules.tabTester"), children: <TesterTab /> },
            { key: "weights", label: t("rules.tabWeights"), children: <WeightsTab /> }
          ]}
        />
      </Card>
    </div>
  );
}
