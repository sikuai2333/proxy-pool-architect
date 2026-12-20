import { DeleteOutlined, EditOutlined, PlayCircleOutlined, PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  App,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Typography
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useState } from "react";

import {
  createSource,
  deleteSource,
  fetchProviders,
  fetchSourceHealth,
  fetchSources,
  runSource,
  updateSource
} from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { StatusTag } from "../components/StatusTag";
import { useI18n, type TranslationKey } from "../i18n";
import type {
  FetchSource,
  FetchSourceFileType,
  FetchSourceInput,
  FetchSourceType,
  ProviderSummary,
  SourceHealthItem
} from "../types";

const SOURCE_TYPES: FetchSourceType[] = ["url_list", "clash", "static"];
const FILE_TYPES: FetchSourceFileType[] = ["all", "http", "https", "socks4", "socks5"];

interface SourceFormValues {
  name: string;
  type: FetchSourceType;
  file_type: FetchSourceFileType;
  enabled: boolean;
  urlsText: string;
  proxiesText: string;
}

function splitLines(value: string | undefined): string[] {
  return (value ?? "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function ProvidersTab() {
  const { t, formatNumber, formatDateTime } = useI18n();
  const query = useQuery({ queryKey: ["providers"], queryFn: fetchProviders });

  const columns: ColumnsType<ProviderSummary> = [
    { title: t("providers.name"), dataIndex: "name", key: "name", render: (value: string) => <strong>{value}</strong> },
    {
      title: t("providers.status"),
      dataIndex: "enabled",
      key: "enabled",
      width: 110,
      render: (enabled: boolean) => (
        <StatusTag tone={enabled ? "success" : "default"}>
          {enabled ? t("providers.enabled") : t("providers.disabled")}
        </StatusTag>
      )
    },
    {
      title: t("providers.fetched"),
      dataIndex: "fetched_count",
      key: "fetched_count",
      width: 120,
      render: (value: number) => formatNumber(value)
    },
    {
      title: t("providers.valid"),
      dataIndex: "valid_count",
      key: "valid_count",
      width: 120,
      render: (value: number) => formatNumber(value)
    },
    {
      title: t("providers.lastFetch"),
      dataIndex: "last_fetch_at",
      key: "last_fetch_at",
      width: 160,
      render: (value: string | null | undefined) => formatDateTime(value)
    },
    {
      title: t("providers.lastError"),
      dataIndex: "last_error",
      key: "last_error",
      render: (value: string | null | undefined) => value ?? "—"
    }
  ];

  return (
    <>
      {query.isError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={t("providers.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}
      <Table<ProviderSummary>
        rowKey="name"
        size="middle"
        loading={query.isLoading}
        columns={columns}
        dataSource={query.data ?? []}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        locale={{ emptyText: t("providers.empty") }}
        scroll={{ x: 820 }}
      />
    </>
  );
}

function SourcesTab() {
  const { t, formatNumber, formatDateTime } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<FetchSource | null>(null);
  const [form] = Form.useForm<SourceFormValues>();
  const watchedType = Form.useWatch("type", form);

  const query = useQuery({ queryKey: ["sources"], queryFn: fetchSources });

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["sources"] });
    void queryClient.invalidateQueries({ queryKey: ["source-health"] });
    void queryClient.invalidateQueries({ queryKey: ["providers"] });
    void queryClient.invalidateQueries({ queryKey: ["proxies"] });
    void queryClient.invalidateQueries({ queryKey: ["stats"] });
  }

  const saveMutation = useMutation({
    mutationFn: async (values: SourceFormValues) => {
      const payload: FetchSourceInput = {
        name: values.name.trim(),
        type: values.type,
        enabled: values.enabled,
        file_type: values.file_type,
        urls: values.type === "static" ? [] : splitLines(values.urlsText),
        proxies: values.type === "static" ? splitLines(values.proxiesText) : []
      };
      if (editing) {
        return updateSource(editing.id, payload);
      }
      return createSource(payload);
    },
    onSuccess: () => {
      void message.success(editing ? t("sources.updated") : t("sources.created"));
      setModalOpen(false);
      setEditing(null);
      form.resetFields();
      invalidateAll();
    }
  });

  const toggleMutation = useMutation({
    mutationFn: (source: FetchSource) => updateSource(source.id, { enabled: !source.enabled }),
    onSuccess: () => invalidateAll(),
    onError: (error) => void message.error(error instanceof Error ? error.message : t("sources.updateError"))
  });

  const runMutation = useMutation({
    mutationFn: runSource,
    onSuccess: (result) => {
      if (result.error) {
        void message.warning(t("sources.runFailed", { name: result.name, error: result.error }));
      } else {
        void message.success(
          t("sources.runDone", { name: result.name, count: formatNumber(result.new_count) })
        );
      }
      invalidateAll();
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("sources.runError"))
  });

  const deleteMutation = useMutation({
    mutationFn: deleteSource,
    onSuccess: () => {
      void message.success(t("sources.deleted"));
      invalidateAll();
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("sources.deleteError"))
  });

  function openCreate() {
    saveMutation.reset();
    setEditing(null);
    form.setFieldsValue({
      name: "",
      type: "url_list",
      file_type: "all",
      enabled: true,
      urlsText: "",
      proxiesText: ""
    });
    setModalOpen(true);
  }

  function openEdit(source: FetchSource) {
    saveMutation.reset();
    setEditing(source);
    form.setFieldsValue({
      name: source.name,
      type: source.type,
      file_type: source.file_type,
      enabled: source.enabled,
      urlsText: source.urls.join("\n"),
      proxiesText: source.proxies.join("\n")
    });
    setModalOpen(true);
  }

  const columns: ColumnsType<FetchSource> = [
    { title: t("sources.name"), dataIndex: "name", key: "name", render: (value: string) => <strong>{value}</strong> },
    {
      title: t("sources.type"),
      dataIndex: "type",
      key: "type",
      width: 150,
      render: (type: FetchSourceType) => t(`sources.type.${type}` as TranslationKey)
    },
    {
      title: t("sources.enabled"),
      dataIndex: "enabled",
      key: "enabled",
      width: 100,
      render: (enabled: boolean, source) => (
        <Switch
          size="small"
          checked={enabled}
          loading={toggleMutation.isPending && toggleMutation.variables?.id === source.id}
          onChange={() => toggleMutation.mutate(source)}
        />
      )
    },
    {
      title: t("sources.targets"),
      key: "targets",
      render: (_, source) =>
        source.type === "static" ? (
          <span className="app-muted">{t("sources.staticCount", { count: source.proxies.length })}</span>
        ) : (
          <span className="app-muted app-mono">
            {source.urls.length > 0 ? source.urls[0] : "—"}
            {source.urls.length > 1 ? ` +${source.urls.length - 1}` : ""}
          </span>
        )
    },
    {
      title: t("sources.updatedAt"),
      dataIndex: "updated_at",
      key: "updated_at",
      width: 160,
      render: (value: string) => formatDateTime(value)
    },
    {
      title: t("common.actions"),
      key: "actions",
      width: 240,
      render: (_, source) => (
        <Space size={4} wrap>
          <Button
            type="link"
            size="small"
            icon={<PlayCircleOutlined />}
            loading={runMutation.isPending && runMutation.variables === source.id}
            onClick={() => runMutation.mutate(source.id)}
          >
            {t("sources.run")}
          </Button>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => openEdit(source)}>
            {t("common.edit")}
          </Button>
          <Popconfirm
            title={t("sources.deleteConfirm", { name: source.name })}
            okButtonProps={{ danger: true }}
            onConfirm={() => deleteMutation.mutate(source.id)}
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
          {t("sources.add")}
        </Button>
        <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
          {t("common.refresh")}
        </Button>
        <Typography.Text type="secondary">{t("sources.description")}</Typography.Text>
      </div>

      {query.isError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={t("sources.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}

      <Table<FetchSource>
        rowKey="id"
        size="middle"
        loading={query.isLoading}
        columns={columns}
        dataSource={query.data ?? []}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        locale={{ emptyText: t("sources.empty") }}
        scroll={{ x: 900 }}
      />

      <Modal
        open={modalOpen}
        title={editing ? t("sources.editTitle") : t("sources.add")}
        okText={t("common.save")}
        confirmLoading={saveMutation.isPending}
        onCancel={() => setModalOpen(false)}
        onOk={() => {
          void form.validateFields().then((values) => saveMutation.mutate(values));
        }}
        forceRender
        width={620}
      >
        <Form form={form} layout="vertical" preserve={false}>
          <Form.Item
            name="name"
            label={t("sources.name")}
            rules={[
              { required: true, message: t("sources.nameRequired") },
              { pattern: /^[A-Za-z0-9][A-Za-z0-9._-]*$/, message: t("sources.namePattern") }
            ]}
          >
            <Input placeholder={t("sources.namePlaceholder")} />
          </Form.Item>
          <Space style={{ width: "100%" }} size={12} wrap>
            <Form.Item name="type" label={t("sources.type")} rules={[{ required: true }]}>
              <Select
                style={{ width: 200 }}
                options={SOURCE_TYPES.map((type) => ({
                  value: type,
                  label: t(`sources.type.${type}` as TranslationKey)
                }))}
              />
            </Form.Item>
            {watchedType !== "static" ? (
              <Form.Item name="file_type" label={t("sources.fileType")}>
                <Select
                  style={{ width: 160 }}
                  options={FILE_TYPES.map((type) => ({ value: type, label: type }))}
                />
              </Form.Item>
            ) : null}
            <Form.Item name="enabled" label={t("sources.enabled")} valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
          {watchedType === "static" ? (
            <Form.Item
              name="proxiesText"
              label={t("sources.proxies")}
              rules={[{ required: true, message: t("sources.proxiesRequired") }]}
            >
              <Input.TextArea rows={5} placeholder={"http://1.2.3.4:8080\nsocks5://user:pass@5.6.7.8:1080"} />
            </Form.Item>
          ) : (
            <Form.Item
              name="urlsText"
              label={t("sources.urls")}
              rules={[{ required: true, message: t("sources.urlsRequired") }]}
            >
              <Input.TextArea rows={5} placeholder="https://example.com/proxies.txt" />
            </Form.Item>
          )}
          {saveMutation.isError ? (
            <Alert
              type="error"
              showIcon
              message={saveMutation.error instanceof Error ? saveMutation.error.message : t("sources.saveError")}
            />
          ) : null}
        </Form>
      </Modal>
    </>
  );
}

function SourceHealthTab() {
  const { t, formatNumber, formatDateTime, formatLatency, formatPercent } = useI18n();
  const query = useQuery({ queryKey: ["source-health"], queryFn: fetchSourceHealth });

  const columns: ColumnsType<SourceHealthItem> = [
    { title: t("health.name"), dataIndex: "name", key: "name", render: (value: string) => <strong>{value}</strong> },
    {
      title: t("health.origin"),
      dataIndex: "origin",
      key: "origin",
      width: 130,
      render: (origin: SourceHealthItem["origin"]) =>
        origin === "dynamic" ? t("health.originDynamic") : t("health.originConfigured")
    },
    {
      title: t("health.status"),
      key: "status",
      width: 180,
      render: (_, item) => (
        <Space direction="vertical" size={2}>
          <StatusTag tone={item.enabled ? "success" : "error"}>
            {item.enabled ? t("providers.enabled") : t("providers.disabled")}
          </StatusTag>
          {item.auto_disabled_reason ? (
            <span className="app-muted" style={{ fontSize: 12 }}>{item.auto_disabled_reason}</span>
          ) : null}
        </Space>
      )
    },
    {
      title: t("health.proxies"),
      key: "proxies",
      width: 170,
      render: (_, item) => (
        <Space direction="vertical" size={0}>
          <span>{t("health.proxiesValue", {
            total: formatNumber(item.total_proxies),
            valid: formatNumber(item.validated_proxies),
            elite: formatNumber(item.elite_proxies)
          })}</span>
          <span className="app-muted" style={{ fontSize: 12 }}>
            {t("health.validRate")}: {item.total_proxies > 0 ? formatPercent(item.validated_proxies / item.total_proxies) : "—"}
          </span>
        </Space>
      )
    },
    {
      title: t("health.latency"),
      dataIndex: "avg_latency_ms",
      key: "avg_latency_ms",
      width: 110,
      render: (value: number | null) => (value === null ? "—" : formatLatency(value))
    },
    {
      title: t("health.successRate"),
      key: "successRate",
      width: 180,
      render: (_, item) => (
        <Space direction="vertical" size={0}>
          <span>{item.attempt_success_rate === null ? "—" : formatPercent(item.attempt_success_rate)}</span>
          {item.validation_attempts > 0 ? (
            <span className="app-muted" style={{ fontSize: 12 }}>
              {t("health.validationSummary", {
                rate: formatPercent(item.validation_success_rate),
                attempts: formatNumber(item.validation_attempts)
              })}
            </span>
          ) : null}
        </Space>
      )
    },
    {
      title: t("health.fetches"),
      key: "fetches",
      width: 150,
      render: (_, item) =>
        t("health.fetchesValue", {
          runs: formatNumber(item.fetch_runs),
          failures: formatNumber(item.fetch_failures),
          streak: formatNumber(item.consecutive_failures)
        })
    },
    {
      title: t("providers.lastFetch"),
      key: "lastFetch",
      width: 180,
      render: (_, item) => (
        <Space direction="vertical" size={0}>
          <span>{formatDateTime(item.last_fetch_at)}</span>
          {item.last_fetch_count !== null ? (
            <span className="app-muted" style={{ fontSize: 12 }}>
              {t("health.fetchedCount", { count: formatNumber(item.last_fetch_count) })}
            </span>
          ) : null}
          {item.last_error ? (
            <Typography.Text type="danger" style={{ fontSize: 12 }}>{item.last_error}</Typography.Text>
          ) : null}
        </Space>
      )
    }
  ];

  return (
    <>
      <div className="app-toolbar">
        <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
          {t("common.refresh")}
        </Button>
        <Typography.Text type="secondary">{t("health.description")}</Typography.Text>
      </div>
      {query.isError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={t("health.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}
      <Table<SourceHealthItem>
        rowKey="name"
        size="middle"
        loading={query.isLoading}
        columns={columns}
        dataSource={query.data ?? []}
        pagination={{ pageSize: 10, hideOnSinglePage: true }}
        locale={{ emptyText: t("health.empty") }}
        scroll={{ x: 1080 }}
      />
    </>
  );
}

export function ProvidersPage() {
  const { t } = useI18n();

  return (
    <div className="app-section-stack">
      <PageHeader title={t("providers.title")} description={t("providers.description")} />
      <Card size="small">
        <Tabs
          items={[
            { key: "providers", label: t("providers.tabProviders"), children: <ProvidersTab /> },
            { key: "sources", label: t("providers.tabSources"), children: <SourcesTab /> },
            { key: "health", label: t("providers.tabHealth"), children: <SourceHealthTab /> }
          ]}
        />
      </Card>
    </div>
  );
}
