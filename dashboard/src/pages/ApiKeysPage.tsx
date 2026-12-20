import {
  BarChartOutlined,
  DeleteOutlined,
  EditOutlined,
  KeyOutlined,
  PlusOutlined,
  ReloadOutlined,
  SyncOutlined
} from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Space,
  Statistic,
  Switch,
  Table,
  Tag,
  Typography
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useState } from "react";

import {
  createApiKey,
  deleteApiKey,
  fetchApiKeyUsage,
  fetchApiKeys,
  rotateSubscriptionToken,
  updateApiKey
} from "../api/endpoints";
import { CopyButton } from "../components/CopyButton";
import { PageHeader } from "../components/PageHeader";
import { useI18n } from "../i18n";
import type {
  ApiKey,
  ApiKeyCreated,
  ApiKeyInput,
  ProxyScheme,
  SubscriptionAnonymity
} from "../types";

const SCHEMES: ProxyScheme[] = ["http", "https", "socks4", "socks5"];
const SUBSCRIPTION_ANONYMITY_OPTIONS: {
  labelKey: "apiKeys.anonElite" | "apiKeys.anonAnonymous";
  value: SubscriptionAnonymity;
}[] = [
  { labelKey: "apiKeys.anonElite", value: "elite" },
  { labelKey: "apiKeys.anonAnonymous", value: "anonymous" }
];

interface KeyFormValues {
  name: string;
  enabled: boolean;
  schemes: ProxyScheme[];
  countriesText: string;
  rate_limit_per_minute: number;
  daily_quota: number;
  subscriptionAnonymity: SubscriptionAnonymity[];
  subscriptionLimit: number;
  subscriptionMaxAgeMinutes: number;
}

const EMPTY_FORM: KeyFormValues = {
  name: "",
  enabled: true,
  schemes: [],
  countriesText: "",
  rate_limit_per_minute: 60,
  daily_quota: 0,
  subscriptionAnonymity: ["elite", "anonymous"],
  subscriptionLimit: 30,
  subscriptionMaxAgeMinutes: 15
};

function issuedUrls(token: string) {
  const base = `${window.location.origin}/api/subscription/${token}`;
  return [
    { label: "Clash", url: `${base}/clash` },
    { label: "V2Ray", url: `${base}/v2ray` },
    { label: "Text", url: `${base}/text` }
  ];
}

function IssuedKeyModal({
  open,
  title,
  apiKey,
  subscriptionToken,
  onClose
}: {
  open: boolean;
  title: string;
  apiKey?: string | null;
  subscriptionToken?: string | null;
  onClose: () => void;
}) {
  const { t } = useI18n();
  return (
    <Modal open={open} title={title} footer={<Button onClick={onClose}>{t("common.close")}</Button>} onCancel={onClose} width={680}>
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Alert type="warning" showIcon message={t("apiKeys.secretOnce")} />
        {apiKey ? (
          <div>
            <Typography.Text strong>{t("apiKeys.apiKey")}</Typography.Text>
            <div className="app-secret-value" style={{ marginTop: 6 }}>
              <code>{apiKey}</code>
              <CopyButton value={apiKey} />
            </div>
            <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0, fontSize: 12 }}>
              {t("apiKeys.apiKeyUsage", { key: apiKey })}
            </Typography.Paragraph>
          </div>
        ) : null}
        {subscriptionToken ? (
          <div>
            <Typography.Text strong>{t("apiKeys.subscriptionToken")}</Typography.Text>
            <div className="app-secret-value" style={{ marginTop: 6 }}>
              <code>{subscriptionToken}</code>
              <CopyButton value={subscriptionToken} />
            </div>
            <Table
              style={{ marginTop: 10 }}
              size="small"
              rowKey="url"
              pagination={false}
              dataSource={issuedUrls(subscriptionToken)}
              columns={[
                { title: t("apiKeys.format"), dataIndex: "label", key: "label", width: 100 },
                {
                  title: t("apiKeys.url"),
                  dataIndex: "url",
                  key: "url",
                  render: (value: string) => <span className="app-mono">{value}</span>
                },
                {
                  title: "",
                  key: "copy",
                  width: 100,
                  render: (_, row: { url: string }) => <CopyButton value={row.url} />
                }
              ]}
            />
            <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0, fontSize: 12 }}>
              {t("apiKeys.subscriptionHint")}
            </Typography.Paragraph>
          </div>
        ) : null}
      </Space>
    </Modal>
  );
}

export function ApiKeysPage() {
  const { t, formatNumber, formatDateTime, formatPercent } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<ApiKey | null>(null);
  const [form] = Form.useForm<KeyFormValues>();
  const [issued, setIssued] = useState<{ title: string; apiKey?: string | null; token?: string | null } | null>(null);
  const [usageKey, setUsageKey] = useState<ApiKey | null>(null);

  const query = useQuery({ queryKey: ["api-keys"], queryFn: fetchApiKeys });
  const usageQuery = useQuery({
    queryKey: ["api-key-usage", usageKey?.id],
    queryFn: () => fetchApiKeyUsage(usageKey?.id as string),
    enabled: Boolean(usageKey)
  });

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: ["api-keys"] });
  }

  const saveMutation = useMutation({
    mutationFn: (values: KeyFormValues) => {
      const payload: ApiKeyInput = {
        name: values.name.trim(),
        enabled: values.enabled,
        allowed_schemes: values.schemes ?? [],
        allowed_countries: (values.countriesText ?? "")
          .split(",")
          .map((item) => item.trim().toUpperCase())
          .filter(Boolean),
        rate_limit_per_minute: values.rate_limit_per_minute ?? 0,
        daily_quota: values.daily_quota ?? 0,
        subscription_limit: values.subscriptionLimit ?? 30,
        subscription_anonymities: values.subscriptionAnonymity ?? ["elite", "anonymous"],
        subscription_max_age_seconds: Math.max(
          0,
          Math.round((values.subscriptionMaxAgeMinutes ?? 15) * 60)
        )
      };
      return editing ? updateApiKey(editing.id, payload) : createApiKey(payload);
    },
    onSuccess: (result) => {
      invalidate();
      setFormOpen(false);
      setEditing(null);
      if ("key" in result) {
        const created = result as ApiKeyCreated;
        setIssued({ title: t("apiKeys.createdTitle"), apiKey: created.key, token: created.subscription_token });
      } else {
        void message.success(t("apiKeys.updated"));
      }
    }
  });

  const toggleMutation = useMutation({
    mutationFn: (key: ApiKey) => updateApiKey(key.id, { enabled: !key.enabled }),
    onSuccess: () => invalidate(),
    onError: (error) => void message.error(error instanceof Error ? error.message : t("apiKeys.updateError"))
  });

  const rotateMutation = useMutation({
    mutationFn: async (key: ApiKey) => ({ key, result: await rotateSubscriptionToken(key.id) }),
    onSuccess: ({ key, result }) => {
      invalidate();
      setIssued({
        title: t("apiKeys.rotatedTitle", { name: key.name }),
        token: result.subscription_token
      });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("apiKeys.rotateError"))
  });

  const deleteMutation = useMutation({
    mutationFn: deleteApiKey,
    onSuccess: () => {
      void message.success(t("apiKeys.deleted"));
      invalidate();
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("apiKeys.deleteError"))
  });

  function openCreate() {
    saveMutation.reset();
    setEditing(null);
    form.setFieldsValue(EMPTY_FORM);
    setFormOpen(true);
  }

  function openEdit(key: ApiKey) {
    saveMutation.reset();
    setEditing(key);
    form.setFieldsValue({
      name: key.name,
      enabled: key.enabled,
      schemes: key.allowed_schemes,
      countriesText: key.allowed_countries.join(", "),
      rate_limit_per_minute: key.rate_limit_per_minute,
      daily_quota: key.daily_quota,
      subscriptionAnonymity:
        key.subscription_anonymities?.length ? key.subscription_anonymities : ["elite", "anonymous"],
      subscriptionLimit: key.subscription_limit ?? 30,
      subscriptionMaxAgeMinutes: Math.round((key.subscription_max_age_seconds ?? 900) / 60)
    });
    setFormOpen(true);
  }

  const columns: ColumnsType<ApiKey> = [
    {
      title: t("apiKeys.name"),
      dataIndex: "name",
      key: "name",
      width: 170,
      render: (value: string) => (
        <Space size={6}>
          <KeyOutlined />
          <strong>{value}</strong>
        </Space>
      )
    },
    {
      title: t("apiKeys.prefix"),
      dataIndex: "key_prefix",
      key: "key_prefix",
      width: 130,
      render: (value: string) => <span className="app-mono">{value}…</span>
    },
    {
      title: t("apiKeys.restrictions"),
      key: "restrictions",
      render: (_, key) => (
        <Space direction="vertical" size={2}>
          <Space size={4} wrap>
            {key.allowed_schemes.length === 0 ? (
              <Tag>{t("apiKeys.anyScheme")}</Tag>
            ) : (
              key.allowed_schemes.map((scheme) => <Tag key={scheme}>{scheme}</Tag>)
            )}
          </Space>
          <Space size={4} wrap>
            {key.allowed_countries.length === 0 ? (
              <Tag>{t("apiKeys.anyCountry")}</Tag>
            ) : (
              key.allowed_countries.map((country) => <Tag key={country}>{country}</Tag>)
            )}
          </Space>
        </Space>
      )
    },
    {
      title: t("apiKeys.limits"),
      key: "limits",
      width: 170,
      render: (_, key) => (
        <Space direction="vertical" size={0}>
          <span>{t("apiKeys.perMinute", { value: key.rate_limit_per_minute > 0 ? formatNumber(key.rate_limit_per_minute) : t("apiKeys.unlimited") })}</span>
          <span className="app-muted" style={{ fontSize: 12 }}>
            {t("apiKeys.perDay", { value: key.daily_quota > 0 ? formatNumber(key.daily_quota) : t("apiKeys.unlimited") })}
          </span>
        </Space>
      )
    },
    {
      title: t("apiKeys.subscriptionColumn"),
      key: "subscription",
      width: 230,
      render: (_, key) => {
        const anonymities = key.subscription_anonymities?.length
          ? key.subscription_anonymities
          : ["elite", "anonymous"];
        const anonymityLabel = anonymities
          .map((value) => (value === "elite" ? t("apiKeys.anonEliteShort") : t("apiKeys.anonAnonymousShort")))
          .join(" + ");
        const ageLabel =
          key.subscription_max_age_seconds > 0
            ? t("apiKeys.minutesShort", { value: Math.round(key.subscription_max_age_seconds / 60) })
            : t("apiKeys.unlimited");
        return (
          <Space direction="vertical" size={0}>
            <span>
              {t("apiKeys.subscriptionSummary", {
                limit: formatNumber(key.subscription_limit ?? 30),
                anonymity: anonymityLabel,
                age: ageLabel
              })}
            </span>
            <span className="app-muted" style={{ fontSize: 12 }}>
              {t("apiKeys.autoSwitchShort")}
            </span>
          </Space>
        );
      }
    },
    {
      title: t("apiKeys.usage"),
      key: "usage",
      width: 190,
      render: (_, key) => (
        <Space direction="vertical" size={0}>
          <span>{t("apiKeys.usageSummary", { today: formatNumber(key.today_requests), total: formatNumber(key.request_count) })}</span>
          <span className="app-muted" style={{ fontSize: 12 }}>
            {t("apiKeys.lastUsed")}: {formatDateTime(key.last_used_at)}
          </span>
        </Space>
      )
    },
    {
      title: t("apiKeys.status"),
      dataIndex: "enabled",
      key: "enabled",
      width: 90,
      render: (enabled: boolean, key) => (
        <Switch
          size="small"
          checked={enabled}
          loading={toggleMutation.isPending && toggleMutation.variables?.id === key.id}
          onChange={() => toggleMutation.mutate(key)}
        />
      )
    },
    {
      title: t("common.actions"),
      key: "actions",
      width: 270,
      fixed: "right",
      render: (_, key) => (
        <Space size={2} wrap>
          <Button type="link" size="small" icon={<BarChartOutlined />} onClick={() => setUsageKey(key)}>
            {t("apiKeys.usageAction")}
          </Button>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => openEdit(key)}>
            {t("common.edit")}
          </Button>
          <Button
            type="link"
            size="small"
            icon={<SyncOutlined />}
            loading={rotateMutation.isPending && rotateMutation.variables?.id === key.id}
            onClick={() => rotateMutation.mutate(key)}
          >
            {t("apiKeys.rotate")}
          </Button>
          <Popconfirm
            title={t("apiKeys.deleteConfirm", { name: key.name })}
            okButtonProps={{ danger: true }}
            onConfirm={() => deleteMutation.mutate(key.id)}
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
    <div className="app-section-stack">
      <PageHeader
        title={t("apiKeys.title")}
        description={t("apiKeys.description")}
        extra={
          <Space wrap>
            <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
              {t("common.refresh")}
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              {t("apiKeys.create")}
            </Button>
          </Space>
        }
      />

      {query.isError ? (
        <Alert
          type="error"
          showIcon
          message={t("apiKeys.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}

      <Card size="small" styles={{ body: { padding: 0 } }}>
        <Table<ApiKey>
          rowKey="id"
          size="middle"
          loading={query.isLoading}
          columns={columns}
          dataSource={query.data ?? []}
          pagination={false}
          locale={{ emptyText: t("apiKeys.empty") }}
          scroll={{ x: 1120 }}
        />
      </Card>

      <Modal
        open={formOpen}
        title={editing ? t("apiKeys.editTitle") : t("apiKeys.createTitle")}
        okText={editing ? t("common.save") : t("apiKeys.create")}
        confirmLoading={saveMutation.isPending}
        onCancel={() => setFormOpen(false)}
        onOk={() => {
          void form.validateFields().then((values) => saveMutation.mutate(values));
        }}
        forceRender
        width={620}
      >
        <Form form={form} layout="vertical">
          <Form.Item
            name="name"
            label={t("apiKeys.name")}
            rules={[{ required: true, whitespace: true, message: t("apiKeys.nameRequired") }]}
          >
            <Input placeholder={t("apiKeys.namePlaceholder")} maxLength={64} />
          </Form.Item>
          <Form.Item name="schemes" label={t("apiKeys.allowedSchemes")}>
            <Checkbox.Group options={SCHEMES} />
          </Form.Item>
          <Form.Item name="countriesText" label={t("apiKeys.allowedCountries")}>
            <Input placeholder={t("apiKeys.countriesPlaceholder")} />
          </Form.Item>
          <Space size={16} wrap>
            <Form.Item name="rate_limit_per_minute" label={t("apiKeys.rateLimit")}>
              <InputNumber min={0} max={100000} style={{ width: 180 }} />
            </Form.Item>
            <Form.Item name="daily_quota" label={t("apiKeys.dailyQuota")}>
              <InputNumber min={0} max={10000000} style={{ width: 180 }} />
            </Form.Item>
            <Form.Item name="enabled" label={t("apiKeys.status")} valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {t("apiKeys.limitsHint")}
          </Typography.Paragraph>
          <Typography.Title level={5} style={{ marginTop: 18, marginBottom: 8 }}>
            {t("apiKeys.subscriptionSection")}
          </Typography.Title>
          <Form.Item
            name="subscriptionAnonymity"
            label={t("apiKeys.subscriptionAnonymities")}
            rules={[
              {
                required: true,
                type: "array",
                min: 1,
                message: t("apiKeys.subscriptionAnonRequired")
              }
            ]}
          >
            <Checkbox.Group
              options={SUBSCRIPTION_ANONYMITY_OPTIONS.map((option) => ({
                label: t(option.labelKey),
                value: option.value
              }))}
            />
          </Form.Item>
          <Space size={16} wrap>
            <Form.Item name="subscriptionLimit" label={t("apiKeys.subscriptionLimit")}>
              <InputNumber min={1} max={500} style={{ width: 180 }} />
            </Form.Item>
            <Form.Item name="subscriptionMaxAgeMinutes" label={t("apiKeys.subscriptionMaxAge")}>
              <InputNumber min={0} max={10080} style={{ width: 180 }} />
            </Form.Item>
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {t("apiKeys.subscriptionDefaultsHint")}
          </Typography.Paragraph>
          <Typography.Paragraph type="secondary" style={{ marginTop: 6, marginBottom: 0 }}>
            {t("apiKeys.subscriptionAutoSwitchHint")}
          </Typography.Paragraph>
          {saveMutation.isError ? (
            <Alert
              style={{ marginTop: 12 }}
              type="error"
              showIcon
              message={saveMutation.error instanceof Error ? saveMutation.error.message : t("apiKeys.saveError")}
            />
          ) : null}
        </Form>
      </Modal>

      <IssuedKeyModal
        open={issued !== null}
        title={issued?.title ?? ""}
        apiKey={issued?.apiKey}
        subscriptionToken={issued?.token}
        onClose={() => setIssued(null)}
      />

      <Drawer
        open={usageKey !== null}
        title={t("apiKeys.usageTitle", { name: usageKey?.name ?? "" })}
        width={520}
        onClose={() => setUsageKey(null)}
      >
        {usageQuery.isLoading ? <Card loading bordered={false} /> : null}
        {usageQuery.isError ? <Alert type="error" showIcon message={t("apiKeys.usageError")} /> : null}
        {usageQuery.data ? (
          <Space direction="vertical" size={16} style={{ width: "100%" }}>
            <Space size={24} wrap>
              <Statistic title={t("apiKeys.today")} value={formatNumber(usageQuery.data.today_requests)} />
              <Statistic title={t("apiKeys.totalRequests")} value={formatNumber(usageQuery.data.request_count)} />
              <Statistic title={t("apiKeys.subscriptionRequests")} value={formatNumber(usageQuery.data.subscription_request_count)} />
            </Space>
            <Table
              rowKey="day"
              size="small"
              pagination={{ pageSize: 10, hideOnSinglePage: true }}
              dataSource={usageQuery.data.days}
              locale={{ emptyText: t("apiKeys.usageEmpty") }}
              columns={[
                { title: t("apiKeys.day"), dataIndex: "day", key: "day" },
                { title: t("apiKeys.requests"), dataIndex: "requests", key: "requests", render: (value: number) => formatNumber(value) },
                {
                  title: t("apiKeys.subscriptionRequests"),
                  dataIndex: "subscription_requests",
                  key: "subscription_requests",
                  render: (value: number) => formatNumber(value)
                }
              ]}
            />
            {usageQuery.data.last_used_at ? (
              <Typography.Text type="secondary">
                {t("apiKeys.lastUsed")}: {formatDateTime(usageQuery.data.last_used_at)}
                {" · "}
                {t("apiKeys.subscriptionRate")}: {formatNumber(usageQuery.data.subscription_request_count)}
                {" "}
                ({formatPercent(
                  usageQuery.data.subscription_request_count + usageQuery.data.request_count > 0
                    ? usageQuery.data.subscription_request_count /
                        (usageQuery.data.subscription_request_count + usageQuery.data.request_count)
                    : 0
                )})
              </Typography.Text>
            ) : null}
          </Space>
        ) : null}
      </Drawer>
    </div>
  );
}
