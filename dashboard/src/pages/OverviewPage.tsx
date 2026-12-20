import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  DatabaseOutlined,
  FieldTimeOutlined,
  FireOutlined,
  GlobalOutlined,
  ReloadOutlined,
  ScheduleOutlined,
  StopOutlined,
  SyncOutlined,
  ThunderboltOutlined
} from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  Col,
  List,
  Progress,
  Row,
  Skeleton,
  Space,
  Statistic,
  Tag
} from "antd";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { fetchEvents, fetchStats } from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { useI18n, type TranslationKey } from "../i18n";
import type { ProxyPool } from "../types";

const POOL_ORDER: ProxyPool[] = ["elite", "checked", "raw", "cooldown", "dead"];

const POOL_META: Record<ProxyPool, { labelKey: TranslationKey; color: string }> = {
  elite: { labelKey: "pool.elite", color: "#52c41a" },
  checked: { labelKey: "pool.checked", color: "#1677ff" },
  raw: { labelKey: "pool.raw", color: "#8c8c8c" },
  cooldown: { labelKey: "pool.cooldown", color: "#faad14" },
  dead: { labelKey: "pool.dead", color: "#ff4d4f" }
};

interface StatCardProps {
  title: string;
  value: string | number;
  icon: ReactNode;
  suffix?: string;
  hint?: string;
}

function StatCard({ title, value, icon, suffix, hint }: StatCardProps) {
  return (
    <Card size="small" styles={{ body: { padding: "16px 18px" } }}>
      <Statistic title={<Space size={6}>{icon}{title}</Space>} value={value} suffix={suffix} />
      {hint ? <div className="app-stat-hint">{hint}</div> : null}
    </Card>
  );
}

export function OverviewPage() {
  const { t, formatNumber, formatDateTime, formatPercent, formatLatency } = useI18n();
  const statsQuery = useQuery({ queryKey: ["stats"], queryFn: fetchStats, refetchInterval: 30000 });
  const eventsQuery = useQuery({
    queryKey: ["events", "overview"],
    queryFn: () => fetchEvents(6, 0),
    refetchInterval: 30000
  });

  if (statsQuery.isLoading) {
    return (
      <div className="app-section-stack">
        <PageHeader title={t("overview.title")} description={t("overview.description")} />
        <Card>
          <Skeleton active paragraph={{ rows: 6 }} />
        </Card>
      </div>
    );
  }

  if (statsQuery.isError || !statsQuery.data) {
    return (
      <div className="app-section-stack">
        <PageHeader title={t("overview.title")} description={t("overview.description")} />
        <Alert
          type="error"
          showIcon
          message={t("overview.loadError")}
          action={<Button size="small" onClick={() => void statsQuery.refetch()}>{t("common.retry")}</Button>}
        />
      </div>
    );
  }

  const stats = statsQuery.data;
  const total = Math.max(stats.total, 1);
  const schedulerRunning = stats.scheduler_status === "running";
  const dbOk = stats.db_status === "ok";

  return (
    <div className="app-section-stack">
      <PageHeader
        title={t("overview.title")}
        description={t("overview.description")}
        extra={
          <Button
            icon={<ReloadOutlined />}
            loading={statsQuery.isFetching}
            onClick={() => void statsQuery.refetch()}
          >
            {t("common.refresh")}
          </Button>
        }
      />

      <Row gutter={[12, 12]}>
        <Col xs={12} sm={8} lg={4}>
          <StatCard title={t("overview.total")} value={formatNumber(stats.total)} icon={<GlobalOutlined />} />
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <StatCard title={t("overview.elite")} value={formatNumber(stats.elite)} icon={<ThunderboltOutlined />} />
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <StatCard title={t("overview.checked")} value={formatNumber(stats.checked)} icon={<CheckCircleOutlined />} />
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <StatCard title={t("overview.raw")} value={formatNumber(stats.raw)} icon={<SyncOutlined />} />
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <StatCard title={t("overview.cooldown")} value={formatNumber(stats.cooldown)} icon={<ClockCircleOutlined />} />
        </Col>
        <Col xs={12} sm={8} lg={4}>
          <StatCard title={t("overview.dead")} value={formatNumber(stats.dead)} icon={<StopOutlined />} />
        </Col>
      </Row>

      <Row gutter={[12, 12]}>
        <Col xs={12} lg={6}>
          <StatCard
            title={t("overview.avgLatency")}
            value={stats.average_latency_ms === null ? "—" : formatNumber(Math.round(stats.average_latency_ms))}
            suffix={stats.average_latency_ms === null ? undefined : "ms"}
            icon={<FieldTimeOutlined />}
          />
        </Col>
        <Col xs={12} lg={6}>
          <StatCard
            title={t("overview.successRate")}
            value={stats.success_rate === null ? "—" : formatPercent(stats.success_rate)}
            icon={<FireOutlined />}
          />
        </Col>
        <Col xs={12} lg={6}>
          <StatCard
            title={t("overview.scheduler")}
            value={schedulerRunning ? t("overview.running") : t("overview.stopped")}
            icon={<ScheduleOutlined />}
            hint={schedulerRunning ? t("overview.schedulerOn") : t("overview.schedulerOff")}
          />
        </Col>
        <Col xs={12} lg={6}>
          <StatCard
            title={t("overview.database")}
            value={dbOk ? t("overview.healthy") : t("overview.unhealthy")}
            icon={<DatabaseOutlined />}
            hint={t("overview.lastFetch") + ": " + formatDateTime(stats.last_fetch_at)}
          />
        </Col>
      </Row>

      {!schedulerRunning ? (
        <Alert
          type="warning"
          showIcon
          message={t("overview.schedulerStoppedTitle")}
          description={t("overview.schedulerStoppedDescription")}
        />
      ) : null}

      <Row gutter={[16, 16]}>
        <Col xs={24} lg={10}>
          <Card title={t("overview.poolDistribution")} size="small">
            <Space direction="vertical" style={{ width: "100%" }} size={14}>
              {POOL_ORDER.map((pool) => {
                const count = stats.pools[pool] ?? 0;
                const meta = POOL_META[pool];
                return (
                  <div key={pool}>
                    <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
                      <span>{t(meta.labelKey)}</span>
                      <span className="app-muted">
                        {formatNumber(count)} · {formatPercent(count / total)}
                      </span>
                    </div>
                    <Progress
                      percent={Math.round((count / total) * 100)}
                      strokeColor={meta.color}
                      showInfo={false}
                      size="small"
                    />
                  </div>
                );
              })}
              <div className="app-muted" style={{ fontSize: 12 }}>
                {t("overview.lastValidation")}: {formatDateTime(stats.last_validate_at)}
                {stats.average_latency_ms !== null
                  ? ` · ${t("overview.avgLatency")} ${formatLatency(stats.average_latency_ms)}`
                  : ""}
              </div>
            </Space>
          </Card>
        </Col>
        <Col xs={24} lg={14}>
          <Card
            title={t("overview.recentEvents")}
            size="small"
            extra={<Link to="/logs">{t("common.viewAll")}</Link>}
          >
            <List
              size="small"
              loading={eventsQuery.isLoading}
              dataSource={eventsQuery.data?.items ?? []}
              locale={{ emptyText: t("overview.noEvents") }}
              renderItem={(event) => (
                <List.Item>
                  <List.Item.Meta
                    title={
                      <Space size={8} wrap>
                        <Tag
                          color={
                            event.level === "error"
                              ? "error"
                              : event.level === "warning"
                                ? "warning"
                                : "default"
                          }
                        >
                          {event.level}
                        </Tag>
                        <span>{event.message}</span>
                      </Space>
                    }
                    description={`${event.type} · ${formatDateTime(event.created_at)}`}
                  />
                </List.Item>
              )}
            />
          </Card>
        </Col>
      </Row>
    </div>
  );
}
