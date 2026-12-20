import { ReloadOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Col, Progress, Row, Space, Statistic, Table, Tabs, Typography } from "antd";

import { fetchGeoSummary } from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { useI18n } from "../i18n";
import type { GeoAsnSummary, GeoCountrySummary } from "../types";

export function GeoPage() {
  const { t, formatNumber, formatLatency } = useI18n();
  const query = useQuery({ queryKey: ["geo"], queryFn: fetchGeoSummary });

  if (query.isLoading) {
    return (
      <div className="app-section-stack">
        <PageHeader title={t("geo.title")} description={t("geo.description")} />
        <Card loading />
      </div>
    );
  }

  if (query.isError || !query.data) {
    return (
      <div className="app-section-stack">
        <PageHeader title={t("geo.title")} description={t("geo.description")} />
        <Alert
          type="error"
          showIcon
          message={t("geo.loadError")}
          action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
        />
      </div>
    );
  }

  const summary = query.data;
  const coverage = summary.coverage;
  const geoTotal = Math.max(coverage.geo_tagged_proxies, 1);

  const countryColumns = [
    { title: t("geo.country"), dataIndex: "country", key: "country", width: 110, render: (value: string) => <strong>{value}</strong> },
    { title: t("geo.total"), dataIndex: "total", key: "total", width: 110, render: (value: number) => formatNumber(value) },
    { title: t("geo.elite"), dataIndex: "elite", key: "elite", width: 110, render: (value: number) => formatNumber(value) },
    {
      title: t("geo.share"),
      key: "share",
      render: (_: unknown, item: GeoCountrySummary) => (
        <Progress percent={Math.round((item.total / geoTotal) * 100)} size="small" style={{ marginBottom: 0 }} />
      )
    },
    {
      title: t("geo.avgLatency"),
      dataIndex: "avg_latency_ms",
      key: "avg_latency_ms",
      width: 130,
      render: (value: number | null) => (value === null ? "—" : formatLatency(value))
    }
  ];

  const asnColumns = [
    { title: "ASN", dataIndex: "asn", key: "asn", width: 130, render: (value: string) => <strong>{value}</strong> },
    { title: t("geo.total"), dataIndex: "total", key: "total", width: 110, render: (value: number) => formatNumber(value) },
    { title: t("geo.elite"), dataIndex: "elite", key: "elite", width: 110, render: (value: number) => formatNumber(value) },
    {
      title: t("geo.share"),
      key: "share",
      render: (_: unknown, item: GeoAsnSummary) => (
        <Progress percent={Math.round((item.total / geoTotal) * 100)} size="small" style={{ marginBottom: 0 }} />
      )
    },
    {
      title: t("geo.avgLatency"),
      dataIndex: "avg_latency_ms",
      key: "avg_latency_ms",
      width: 130,
      render: (value: number | null) => (value === null ? "—" : formatLatency(value))
    }
  ];

  return (
    <div className="app-section-stack">
      <PageHeader
        title={t("geo.title")}
        description={t("geo.description")}
        extra={
          <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>
            {t("common.refresh")}
          </Button>
        }
      />

      {!coverage.geo_enabled ? (
        <Alert type="info" showIcon message={t("geo.disabledTitle")} description={t("geo.disabledDescription")} />
      ) : null}

      <Row gutter={[12, 12]}>
        <Col xs={12} lg={6}>
          <Card size="small">
            <Statistic title={t("geo.totalProxies")} value={formatNumber(coverage.total_proxies)} />
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card size="small">
            <Statistic title={t("geo.geoTagged")} value={formatNumber(coverage.geo_tagged_proxies)} />
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card size="small">
            <Statistic title={t("geo.unresolved")} value={formatNumber(coverage.unresolved_proxies)} />
          </Card>
        </Col>
        <Col xs={12} lg={6}>
          <Card size="small">
            <Statistic
              title={t("geo.coverage")}
              value={coverage.total_proxies > 0 ? Math.round((coverage.geo_tagged_proxies / coverage.total_proxies) * 100) : 0}
              suffix="%"
            />
          </Card>
        </Col>
      </Row>

      <Card size="small">
        <Space direction="vertical" size={4} style={{ marginBottom: 8 }}>
          <Typography.Text type="secondary">
            {t("geo.sourceFile")}: <span className="app-mono">{coverage.geo_file}</span>
            {coverage.geo_file_exists ? "" : ` (${t("geo.fileMissing")})`}
          </Typography.Text>
        </Space>
        <Tabs
          items={[
            {
              key: "countries",
              label: t("geo.countriesTab"),
              children: (
                <Table<GeoCountrySummary>
                  rowKey="country"
                  size="middle"
                  dataSource={summary.countries}
                  columns={countryColumns}
                  pagination={{ pageSize: 10, hideOnSinglePage: true }}
                  locale={{ emptyText: t("geo.empty") }}
                />
              )
            },
            {
              key: "asns",
              label: t("geo.asnsTab"),
              children: (
                <Table<GeoAsnSummary>
                  rowKey="asn"
                  size="middle"
                  dataSource={summary.asns}
                  columns={asnColumns}
                  pagination={{ pageSize: 10, hideOnSinglePage: true }}
                  locale={{ emptyText: t("geo.empty") }}
                />
              )
            }
          ]}
        />
      </Card>
    </div>
  );
}
