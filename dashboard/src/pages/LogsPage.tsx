import { ReloadOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Space, Switch, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useState } from "react";

import { fetchEvents } from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { useI18n } from "../i18n";
import type { EventLogEntry } from "../types";

export function LogsPage() {
  const { t, formatNumber, formatDateTime } = useI18n();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [autoRefresh, setAutoRefresh] = useState(true);

  const query = useQuery({
    queryKey: ["events", page, pageSize],
    queryFn: () => fetchEvents(pageSize, (page - 1) * pageSize),
    refetchInterval: autoRefresh ? 5000 : false,
    placeholderData: (previous) => previous
  });

  const columns: ColumnsType<EventLogEntry> = [
    {
      title: t("logs.level"),
      dataIndex: "level",
      key: "level",
      width: 100,
      render: (level: EventLogEntry["level"]) => (
        <Tag color={level === "error" ? "error" : level === "warning" ? "warning" : "default"}>{level}</Tag>
      )
    },
    {
      title: t("logs.time"),
      dataIndex: "created_at",
      key: "created_at",
      width: 170,
      render: (value: string) => formatDateTime(value)
    },
    { title: t("logs.type"), dataIndex: "type", key: "type", width: 220, render: (value: string) => <span className="app-mono">{value}</span> },
    { title: t("logs.message"), dataIndex: "message", key: "message" }
  ];

  return (
    <div className="app-section-stack">
      <PageHeader title={t("logs.title")} description={t("logs.description")} />

      <Card size="small">
        <Space wrap>
          <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
            {t("common.refresh")}
          </Button>
          <Space>
            <Switch size="small" checked={autoRefresh} onChange={setAutoRefresh} />
            <Typography.Text>{t("logs.autoRefresh")}</Typography.Text>
          </Space>
        </Space>
      </Card>

      {query.isError ? (
        <Alert
          type="error"
          showIcon
          message={t("logs.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}

      <Card size="small" styles={{ body: { padding: 0 } }}>
        <Table<EventLogEntry>
          rowKey="id"
          size="middle"
          loading={query.isLoading}
          columns={columns}
          dataSource={query.data?.items ?? []}
          locale={{ emptyText: t("logs.empty") }}
          scroll={{ x: 760 }}
          pagination={{
            current: page,
            pageSize,
            total: query.data?.total ?? 0,
            showSizeChanger: true,
            showTotal: (total) => t("common.totalItems", { total: formatNumber(total) }),
            onChange: (nextPage, nextSize) => {
              setPage(nextSize !== pageSize ? 1 : nextPage);
              setPageSize(nextSize);
            }
          }}
        />
      </Card>
    </div>
  );
}
