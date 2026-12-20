import { PlayCircleOutlined, ReloadOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, App, Button, Card, InputNumber, Space, Statistic, Table, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useState } from "react";

import { fetchValidationJobs, startValidation } from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { StatusTag } from "../components/StatusTag";
import { useI18n } from "../i18n";
import type { ValidationJob } from "../types";

export function ValidationPage() {
  const { t, formatNumber, formatDateTime } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [limit, setLimit] = useState<number | null>(50);

  const query = useQuery({
    queryKey: ["validation-jobs", page, pageSize],
    queryFn: () => fetchValidationJobs(pageSize, (page - 1) * pageSize),
    placeholderData: (previous) => previous
  });

  const runMutation = useMutation({
    mutationFn: () => startValidation(limit ?? undefined),
    onSuccess: (job) => {
      void message.success(t("validation.runDone", { count: formatNumber(job.checked_count) }));
      setPage(1);
      void queryClient.invalidateQueries({ queryKey: ["validation-jobs"] });
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
      void queryClient.invalidateQueries({ queryKey: ["proxies"] });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("validation.runError"))
  });

  const columns: ColumnsType<ValidationJob> = [
    {
      title: "ID",
      dataIndex: "id",
      key: "id",
      width: 170,
      render: (value: string) => <span className="app-mono">{value}</span>
    },
    {
      title: t("validation.status"),
      dataIndex: "status",
      key: "status",
      width: 110,
      render: (status: ValidationJob["status"]) => (
        <StatusTag tone={status === "finished" ? "success" : status === "failed" ? "error" : "processing"}>
          {status}
        </StatusTag>
      )
    },
    {
      title: t("validation.startedAt"),
      dataIndex: "started_at",
      key: "started_at",
      width: 160,
      render: (value: string) => formatDateTime(value)
    },
    {
      title: t("validation.finishedAt"),
      dataIndex: "finished_at",
      key: "finished_at",
      width: 160,
      render: (value: string | null | undefined) => formatDateTime(value)
    },
    { title: t("validation.checked"), dataIndex: "checked_count", key: "checked_count", width: 100, render: (v: number) => formatNumber(v) },
    { title: t("validation.success"), dataIndex: "success_count", key: "success_count", width: 100, render: (v: number) => formatNumber(v) },
    { title: t("validation.failed"), dataIndex: "fail_count", key: "fail_count", width: 100, render: (v: number) => formatNumber(v) },
    { title: t("validation.timeout"), dataIndex: "timeout_count", key: "timeout_count", width: 100, render: (v: number) => formatNumber(v) }
  ];

  const lastJob = query.data?.items[0];

  return (
    <div className="app-section-stack">
      <PageHeader title={t("validation.title")} description={t("validation.description")} />

      <Card size="small">
        <Space wrap size={16} align="center">
          <Space>
            <Typography.Text>{t("validation.batchSize")}</Typography.Text>
            <InputNumber min={1} max={2000} value={limit} onChange={setLimit} style={{ width: 120 }} />
          </Space>
          <Button
            type="primary"
            icon={<PlayCircleOutlined />}
            loading={runMutation.isPending}
            onClick={() => runMutation.mutate()}
          >
            {t("validation.runNow")}
          </Button>
          <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
            {t("common.refresh")}
          </Button>
          <Typography.Text type="secondary">{t("validation.runHint")}</Typography.Text>
        </Space>
      </Card>

      {lastJob ? (
        <Space size={32} wrap>
          <Statistic title={t("validation.lastChecked")} value={formatNumber(lastJob.checked_count)} />
          <Statistic title={t("validation.lastSuccess")} value={formatNumber(lastJob.success_count)} />
          <Statistic title={t("validation.lastFailed")} value={formatNumber(lastJob.fail_count)} />
          <Statistic title={t("validation.lastTimeout")} value={formatNumber(lastJob.timeout_count)} />
        </Space>
      ) : null}

      {query.isError ? (
        <Alert
          type="error"
          showIcon
          message={t("validation.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      ) : null}

      <Card size="small" styles={{ body: { padding: 0 } }}>
        <Table<ValidationJob>
          rowKey="id"
          size="middle"
          loading={query.isLoading}
          columns={columns}
          dataSource={query.data?.items ?? []}
          locale={{ emptyText: t("validation.empty") }}
          scroll={{ x: 920 }}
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
