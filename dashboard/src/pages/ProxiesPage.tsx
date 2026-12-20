import { DeleteOutlined, ImportOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Typography
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useState } from "react";

import {
  deleteProxy,
  fetchProxy,
  fetchProxyFilterOptions,
  fetchProxyList,
  importProxyUrl
} from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { StatusTag } from "../components/StatusTag";
import { useI18n, type TranslationKey } from "../i18n";
import type {
  ProxyAnonymity,
  ProxyEndpoint,
  ProxyListQuery,
  ProxyPool,
  ProxyScheme,
  ProxyUrlImportFileType
} from "../types";

const POOLS: ProxyPool[] = ["elite", "checked", "raw", "cooldown", "dead"];
const SCHEMES: ProxyScheme[] = ["http", "https", "socks4", "socks5"];
const ANONYMITY: ProxyAnonymity[] = ["elite", "anonymous", "transparent", "unknown"];
const IMPORT_TYPES: ProxyUrlImportFileType[] = ["auto", "http", "https", "socks4", "socks5", "all", "clash", "v2ray"];

const POOL_TONE: Record<ProxyPool, "success" | "processing" | "default" | "warning" | "error"> = {
  elite: "success",
  checked: "processing",
  raw: "default",
  cooldown: "warning",
  dead: "error"
};

interface FiltersState {
  pool?: ProxyPool;
  scheme?: ProxyScheme;
  anonymity?: ProxyAnonymity;
  country?: string;
  source?: string;
  minScore?: number;
  q?: string;
}

function toQuery(filters: FiltersState, page: number, pageSize: number): ProxyListQuery {
  return {
    pool: filters.pool,
    scheme: filters.scheme,
    anonymity: filters.anonymity,
    country: filters.country,
    source: filters.source,
    min_score: filters.minScore,
    q: filters.q?.trim() || undefined,
    limit: pageSize,
    offset: (page - 1) * pageSize
  };
}

export function ProxiesPage() {
  const { t, formatNumber, formatDateTime, formatLatency } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const [draft, setDraft] = useState<FiltersState>({});
  const [filters, setFilters] = useState<FiltersState>({});
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importForm] = Form.useForm<{ url: string; file_type: ProxyUrlImportFileType }>();

  const optionsQuery = useQuery({ queryKey: ["proxy-options"], queryFn: fetchProxyFilterOptions });
  const listQuery = useQuery({
    queryKey: ["proxies", filters, page, pageSize],
    queryFn: () => fetchProxyList(toQuery(filters, page, pageSize)),
    placeholderData: (previous) => previous
  });
  const detailQuery = useQuery({
    queryKey: ["proxy", selectedId],
    queryFn: () => fetchProxy(selectedId as string),
    enabled: Boolean(selectedId)
  });

  const deleteMutation = useMutation({
    mutationFn: deleteProxy,
    onSuccess: () => {
      void message.success(t("proxies.deleted"));
      void queryClient.invalidateQueries({ queryKey: ["proxies"] });
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
      void queryClient.invalidateQueries({ queryKey: ["proxy-options"] });
    },
    onError: (error) => {
      void message.error(t("proxies.deleteError") + ": " + (error instanceof Error ? error.message : ""));
    }
  });

  const importMutation = useMutation({
    mutationFn: (values: { url: string; file_type: ProxyUrlImportFileType }) =>
      importProxyUrl(values.url.trim(), values.file_type),
    onSuccess: (result) => {
      void message.success(
        t("proxies.importDone", {
          stored: formatNumber(result.stored_count),
          valid: formatNumber(result.valid_count)
        })
      );
      setImportOpen(false);
      importForm.resetFields();
      setPage(1);
      void queryClient.invalidateQueries({ queryKey: ["proxies"] });
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
      void queryClient.invalidateQueries({ queryKey: ["proxy-options"] });
      void queryClient.invalidateQueries({ queryKey: ["providers"] });
    }
  });

  function applyFilters() {
    setPage(1);
    setFilters({ ...draft, q: draft.q?.trim() || undefined });
  }

  function resetFilters() {
    setDraft({});
    setFilters({});
    setPage(1);
  }

  const columns: ColumnsType<ProxyEndpoint> = [
    {
      title: t("proxies.address"),
      dataIndex: "host",
      key: "host",
      width: 240,
      render: (_, proxy) => (
        <Space direction="vertical" size={2}>
          <Space size={6}>
            <Tag>{proxy.scheme}</Tag>
            <span className="app-mono">
              {proxy.host}:{proxy.port}
            </span>
          </Space>
          {proxy.auth_required ? <Tag color="gold">{t("proxies.authRequired")}</Tag> : null}
        </Space>
      )
    },
    {
      title: t("proxies.status"),
      dataIndex: "status",
      key: "status",
      width: 100,
      render: (status: ProxyPool) => (
        <StatusTag tone={POOL_TONE[status]}>{t(`pool.${status}` as TranslationKey)}</StatusTag>
      )
    },
    {
      title: t("proxies.anonymity"),
      dataIndex: "anonymity",
      key: "anonymity",
      width: 110
    },
    {
      title: t("proxies.location"),
      key: "location",
      width: 120,
      render: (_, proxy) => (
        <Space direction="vertical" size={0}>
          <span>{proxy.country ?? "—"}</span>
          <span className="app-muted" style={{ fontSize: 12 }}>
            {proxy.asn ?? ""}
          </span>
        </Space>
      )
    },
    {
      title: t("proxies.score"),
      dataIndex: "score",
      key: "score",
      width: 80,
      sorter: false
    },
    {
      title: t("proxies.latency"),
      dataIndex: "latency_ms",
      key: "latency_ms",
      width: 100,
      render: (value: number | null | undefined) => formatLatency(value ?? null)
    },
    {
      title: t("proxies.source"),
      dataIndex: "source",
      key: "source",
      ellipsis: true
    },
    {
      title: t("proxies.checkedAt"),
      dataIndex: "last_checked_at",
      key: "last_checked_at",
      width: 150,
      render: (value: string | null | undefined) => formatDateTime(value)
    },
    {
      title: t("common.actions"),
      key: "actions",
      width: 150,
      fixed: "right",
      render: (_, proxy) => (
        <Space size={4}>
          <Button type="link" size="small" onClick={() => setSelectedId(proxy.id)}>
            {t("common.details")}
          </Button>
          <Popconfirm
            title={t("proxies.deleteConfirm")}
            okButtonProps={{ danger: true, loading: deleteMutation.isPending }}
            onConfirm={() => deleteMutation.mutate(proxy.id)}
          >
            <Button type="link" danger size="small" icon={<DeleteOutlined />}>
              {t("common.delete")}
            </Button>
          </Popconfirm>
        </Space>
      )
    }
  ];

  const detail = detailQuery.data;

  return (
    <div className="app-section-stack">
      <PageHeader
        title={t("proxies.title")}
        description={t("proxies.description")}
        extra={
          <Space wrap>
            <Button icon={<ReloadOutlined />} loading={listQuery.isFetching} onClick={() => void listQuery.refetch()}>
              {t("common.refresh")}
            </Button>
            <Button type="primary" icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>
              {t("proxies.import")}
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Space wrap size={[8, 8]} style={{ width: "100%" }}>
          <Select
            allowClear
            placeholder={t("proxies.pool")}
            style={{ width: 130 }}
            value={draft.pool}
            options={POOLS.map((pool) => ({ value: pool, label: t(`pool.${pool}` as TranslationKey) }))}
            onChange={(value) => setDraft({ ...draft, pool: value })}
          />
          <Select
            allowClear
            placeholder={t("proxies.scheme")}
            style={{ width: 110 }}
            value={draft.scheme}
            options={SCHEMES.map((scheme) => ({ value: scheme, label: scheme }))}
            onChange={(value) => setDraft({ ...draft, scheme: value })}
          />
          <Select
            allowClear
            placeholder={t("proxies.anonymity")}
            style={{ width: 140 }}
            value={draft.anonymity}
            options={ANONYMITY.map((level) => ({ value: level, label: level }))}
            onChange={(value) => setDraft({ ...draft, anonymity: value })}
          />
          <Select
            allowClear
            showSearch
            placeholder={t("proxies.country")}
            style={{ width: 120 }}
            value={draft.country}
            options={(optionsQuery.data?.countries ?? []).map((code) => ({ value: code, label: code }))}
            onChange={(value) => setDraft({ ...draft, country: value })}
          />
          <Select
            allowClear
            showSearch
            placeholder={t("proxies.source")}
            style={{ width: 180 }}
            value={draft.source}
            options={(optionsQuery.data?.sources ?? []).map((name) => ({ value: name, label: name }))}
            onChange={(value) => setDraft({ ...draft, source: value })}
          />
          <InputNumber
            min={0}
            max={100}
            placeholder={t("proxies.minScore")}
            style={{ width: 130 }}
            value={draft.minScore}
            onChange={(value) => setDraft({ ...draft, minScore: value ?? undefined })}
          />
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder={t("proxies.searchPlaceholder")}
            style={{ width: 200 }}
            value={draft.q ?? ""}
            onChange={(event) => setDraft({ ...draft, q: event.target.value })}
            onPressEnter={applyFilters}
          />
          <Button type="primary" onClick={applyFilters}>
            {t("common.search")}
          </Button>
          <Button onClick={resetFilters}>{t("common.reset")}</Button>
        </Space>
      </Card>

      {listQuery.isError ? (
        <Alert
          type="error"
          showIcon
          message={t("proxies.loadError")}
          action={<Button size="small" onClick={() => void listQuery.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}

      <Card size="small" styles={{ body: { padding: 0 } }}>
        <Table<ProxyEndpoint>
          rowKey="id"
          size="middle"
          loading={listQuery.isLoading}
          columns={columns}
          dataSource={listQuery.data?.items ?? []}
          scroll={{ x: 1080 }}
          locale={{ emptyText: t("proxies.empty") }}
          pagination={{
            current: page,
            pageSize,
            total: listQuery.data?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: [10, 20, 50, 100],
            showTotal: (total) => t("common.totalItems", { total: formatNumber(total) }),
            onChange: (nextPage, nextSize) => {
              setPage(nextSize !== pageSize ? 1 : nextPage);
              setPageSize(nextSize);
            }
          }}
        />
      </Card>

      <Drawer
        open={selectedId !== null}
        width={520}
        title={t("proxies.detailTitle")}
        onClose={() => setSelectedId(null)}
        destroyOnClose
      >
        {detailQuery.isLoading ? <Card loading bordered={false} /> : null}
        {detailQuery.isError ? (
          <Alert type="error" showIcon message={t("proxies.detailError")} />
        ) : null}
        {detail ? (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="ID">
              <Typography.Text copyable className="app-mono">{detail.id}</Typography.Text>
            </Descriptions.Item>
            <Descriptions.Item label={t("proxies.address")}>
              <span className="app-mono">{detail.scheme}://{detail.host}:{detail.port}</span>
            </Descriptions.Item>
            <Descriptions.Item label={t("proxies.status")}>
              <StatusTag tone={POOL_TONE[detail.status]}>{t(`pool.${detail.status}` as TranslationKey)}</StatusTag>
            </Descriptions.Item>
            <Descriptions.Item label={t("proxies.source")}>{detail.source}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.location")}>
              {detail.country ?? "—"} · {detail.asn ?? "—"}
            </Descriptions.Item>
            <Descriptions.Item label={t("proxies.anonymity")}>{detail.anonymity}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.score")}>{detail.score}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.latency")}>{formatLatency(detail.latency_ms ?? null)}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.counts")}>
              {t("proxies.countsValue", {
                success: formatNumber(detail.success_count),
                fail: formatNumber(detail.fail_count),
                streak: formatNumber(detail.consecutive_fail_count ?? 0)
              })}
            </Descriptions.Item>
            <Descriptions.Item label={t("proxies.authRequired")}>
              {detail.auth_required ? t("common.yes") : t("common.no")}
            </Descriptions.Item>
            <Descriptions.Item label={t("proxies.checkedAt")}>{formatDateTime(detail.last_checked_at)}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.lastSuccess")}>{formatDateTime(detail.last_success_at)}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.lastError")}>{detail.last_error ?? "—"}</Descriptions.Item>
            <Descriptions.Item label={t("proxies.cooldownUntil")}>{formatDateTime(detail.cooldown_until)}</Descriptions.Item>
          </Descriptions>
        ) : null}
      </Drawer>

      <Modal
        open={importOpen}
        title={t("proxies.importTitle")}
        confirmLoading={importMutation.isPending}
        okText={t("proxies.importSubmit")}
        onCancel={() => setImportOpen(false)}
        onOk={() => {
          void importForm.validateFields().then((values) => importMutation.mutate(values));
        }}
        destroyOnClose
      >
        <Form
          form={importForm}
          layout="vertical"
          initialValues={{ file_type: "all" }}
          preserve={false}
        >
          <Form.Item
            name="url"
            label={t("proxies.importUrl")}
            rules={[{ required: true, message: t("proxies.importUrlRequired") }]}
          >
            <Input placeholder="https://example.com/proxies.txt" />
          </Form.Item>
          <Form.Item name="file_type" label={t("proxies.importFileType")}>
            <Select options={IMPORT_TYPES.map((item) => ({ value: item, label: item }))} />
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {t("proxies.importHint")}
          </Typography.Paragraph>
          {importMutation.isError ? (
            <Alert
              style={{ marginTop: 12 }}
              type="error"
              showIcon
              message={t("proxies.importError")}
              description={importMutation.error instanceof Error ? importMutation.error.message : undefined}
            />
          ) : null}
        </Form>
      </Modal>
    </div>
  );
}
