import { DownloadOutlined, PlayCircleOutlined, UploadOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  App,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Radio,
  Space,
  Switch,
  Tabs,
  Tag,
  Typography,
  Upload
} from "antd";
import type { UploadProps } from "antd";
import { useState } from "react";

import {
  exportConfigText,
  fetchCleanupPolicy,
  fetchDashboardSettings,
  fetchSecuritySettings,
  importConfigText,
  runCleanup,
  updateCleanupPolicy,
  updateDashboardSettings,
  updateSecuritySettings
} from "../api/endpoints";
import { PageHeader } from "../components/PageHeader";
import { useI18n } from "../i18n";
import type { CleanupSettings, DashboardSettings, SecuritySettingsInput } from "../types";

function RuntimeSettingsTab() {
  const { t } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<DashboardSettings>();
  const query = useQuery({ queryKey: ["settings"], queryFn: fetchDashboardSettings });

  const mutation = useMutation({
    mutationFn: updateDashboardSettings,
    onSuccess: (saved) => {
      form.setFieldsValue(saved);
      void message.success(t("settings.saved"));
      void queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("settings.saveError"))
  });

  if (query.isLoading) {
    return <Card loading bordered={false} />;
  }
  if (query.isError || !query.data) {
    return (
      <Alert
        type="error"
        showIcon
        message={t("settings.loadError")}
        action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
      />
    );
  }

  return (
    <Form
      form={form}
      layout="vertical"
      initialValues={query.data}
      onFinish={(values) => mutation.mutate(values)}
    >
      <Typography.Paragraph type="secondary">{t("settings.runtimeHint")}</Typography.Paragraph>
      <Space size={16} wrap align="start">
        <Form.Item name="fetch_interval_seconds" label={t("settings.fetchInterval")} rules={[{ required: true }]}>
          <InputNumber min={60} max={604800} style={{ width: 190 }} />
        </Form.Item>
        <Form.Item name="validate_interval_seconds" label={t("settings.validateInterval")} rules={[{ required: true }]}>
          <InputNumber min={30} max={604800} style={{ width: 190 }} />
        </Form.Item>
        <Form.Item name="validate_timeout_seconds" label={t("settings.validateTimeout")} rules={[{ required: true }]}>
          <InputNumber min={1} max={120} step={0.5} style={{ width: 190 }} />
        </Form.Item>
        <Form.Item name="validate_concurrency" label={t("settings.validateConcurrency")} rules={[{ required: true }]}>
          <InputNumber min={1} max={500} style={{ width: 190 }} />
        </Form.Item>
        <Form.Item name="min_elite_score" label={t("settings.minEliteScore")} rules={[{ required: true }]}>
          <InputNumber min={0} max={100} style={{ width: 190 }} />
        </Form.Item>
        <Form.Item name="cooldown_seconds" label={t("settings.cooldown")} rules={[{ required: true }]}>
          <InputNumber min={1} max={2592000} style={{ width: 190 }} />
        </Form.Item>
      </Space>

      <Typography.Title level={5}>{t("settings.safeNetworking")}</Typography.Title>
      <Space direction="vertical" size={12} style={{ width: "100%" }}>
        <Form.Item name={["safe_networking", "authorized_targets_only"]} valuePropName="checked" style={{ marginBottom: 0 }}>
          <Switch />
        </Form.Item>
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{t("settings.authorizedTargets")}</Typography.Text>
          <Typography.Text type="secondary">{t("settings.authorizedTargetsHint")}</Typography.Text>
        </Space>
        <Form.Item name={["safe_networking", "block_private_networks"]} valuePropName="checked" style={{ marginBottom: 0 }}>
          <Switch />
        </Form.Item>
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{t("settings.blockPrivate")}</Typography.Text>
          <Typography.Text type="secondary">{t("settings.blockPrivateHint")}</Typography.Text>
        </Space>
        <Form.Item name={["safe_networking", "mask_proxy_credentials"]} valuePropName="checked" style={{ marginBottom: 0 }}>
          <Switch />
        </Form.Item>
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{t("settings.maskCredentials")}</Typography.Text>
          <Typography.Text type="secondary">{t("settings.maskCredentialsHint")}</Typography.Text>
        </Space>
      </Space>

      <div style={{ marginTop: 20 }}>
        <Button type="primary" htmlType="submit" loading={mutation.isPending}>
          {t("common.save")}
        </Button>
      </div>
    </Form>
  );
}

interface SecurityFormValues {
  current_password: string;
  username?: string;
  password?: string;
  confirm_password?: string;
}

function SecurityTab() {
  const { t } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<SecurityFormValues>();
  const query = useQuery({ queryKey: ["security-settings"], queryFn: fetchSecuritySettings });

  const mutation = useMutation({
    mutationFn: (values: SecurityFormValues) => {
      const payload: SecuritySettingsInput = {
        current_password: values.current_password,
        username: values.username?.trim() || undefined,
        password: values.password || undefined
      };
      return updateSecuritySettings(payload);
    },
    onSuccess: () => {
      void message.success(t("security.saved"));
      form.setFieldsValue({ current_password: "", username: "", password: "", confirm_password: "" });
      void queryClient.invalidateQueries({ queryKey: ["security-settings"] });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("security.saveError"))
  });

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
        {t("security.description")}
      </Typography.Paragraph>

      {query.data ? (
        <Space wrap>
          <Tag color={query.data.auth_source === "runtime" ? "blue" : "default"}>
            {t("security.sourceLabel")}: {t(`security.source.${query.data.auth_source}`)}
          </Tag>
          <Tag>{t("security.usernameLabel")}: {query.data.username ?? "—"}</Tag>
          <Tag color={query.data.turnstile_enabled ? "success" : "default"}>
            {t("security.turnstileLabel")}: {query.data.turnstile_enabled ? t("security.turnstileOn") : t("security.turnstileOff")}
          </Tag>
        </Space>
      ) : null}

      <Form
        form={form}
        layout="vertical"
        style={{ maxWidth: 460 }}
        onFinish={(values) => mutation.mutate(values)}
      >
        <Form.Item
          name="username"
          label={t("security.newUsername")}
          extra={t("security.newUsernameHint")}
        >
          <Input autoComplete="username" maxLength={128} />
        </Form.Item>
        <Form.Item
          name="password"
          label={t("security.newPassword")}
          rules={[{ min: 8, message: t("security.passwordMin") }]}
          extra={t("security.newPasswordHint")}
        >
          <Input.Password autoComplete="new-password" />
        </Form.Item>
        <Form.Item
          name="confirm_password"
          label={t("security.confirmPassword")}
          dependencies={["password"]}
          rules={[
            ({ getFieldValue }) => ({
              validator(_, value) {
                const password = getFieldValue("password");
                if (!password || password === value) {
                  return Promise.resolve();
                }
                return Promise.reject(new Error(t("security.passwordMismatch")));
              }
            })
          ]}
        >
          <Input.Password autoComplete="new-password" />
        </Form.Item>
        <Form.Item
          name="current_password"
          label={t("security.currentPassword")}
          rules={[{ required: true, message: t("security.currentRequired") }]}
        >
          <Input.Password autoComplete="current-password" />
        </Form.Item>
        <Button type="primary" htmlType="submit" loading={mutation.isPending}>
          {t("security.save")}
        </Button>
      </Form>
    </Space>
  );
}

function CleanupTab() {
  const { t, formatNumber } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<CleanupSettings>();
  const query = useQuery({ queryKey: ["cleanup-settings"], queryFn: fetchCleanupPolicy });

  const saveMutation = useMutation({
    mutationFn: updateCleanupPolicy,
    onSuccess: (saved) => {
      form.setFieldsValue(saved);
      void message.success(t("cleanup.saved"));
      void queryClient.invalidateQueries({ queryKey: ["cleanup-settings"] });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("cleanup.saveError"))
  });

  const runMutation = useMutation({
    mutationFn: runCleanup,
    onSuccess: (result) => {
      void message.success(
        t("cleanup.runResult", {
          total: formatNumber(result.total_removed),
          duplicates: formatNumber(result.removed_duplicates),
          overLimit: formatNumber(result.removed_over_limit),
          lowScore: formatNumber(result.removed_low_score),
          staleRaw: formatNumber(result.removed_stale_raw)
        })
      );
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
      void queryClient.invalidateQueries({ queryKey: ["proxies"] });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("cleanup.runError"))
  });

  if (query.isLoading) {
    return <Card loading bordered={false} />;
  }
  if (query.isError || !query.data) {
    return (
      <Alert
        type="error"
        showIcon
        message={t("cleanup.loadError")}
        action={<Button size="small" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
      />
    );
  }

  return (
    <Form form={form} layout="vertical" initialValues={query.data} onFinish={(values) => saveMutation.mutate(values)}>
      <Typography.Paragraph type="secondary">{t("cleanup.description")}</Typography.Paragraph>
      <Space size={16} wrap align="start">
        <Form.Item name="source_retention_limit" label={t("cleanup.retentionLimit")} rules={[{ required: true }]}>
          <InputNumber min={0} max={1000000} style={{ width: 220 }} />
        </Form.Item>
        <Form.Item name="low_score_threshold" label={t("cleanup.lowScoreThreshold")} rules={[{ required: true }]}>
          <InputNumber min={-100} max={100} style={{ width: 180 }} />
        </Form.Item>
        <Form.Item name="low_score_max_age_seconds" label={t("cleanup.lowScoreAge")} rules={[{ required: true }]}>
          <InputNumber min={60} max={31536000} style={{ width: 240 }} />
        </Form.Item>
        <Form.Item name="stale_raw_max_age_seconds" label={t("cleanup.staleRawAge")} rules={[{ required: true }]}>
          <InputNumber min={60} max={31536000} style={{ width: 240 }} />
        </Form.Item>
      </Space>
      <Space direction="vertical" size={10} style={{ width: "100%" }}>
        <Space>
          <Form.Item name="enabled" valuePropName="checked" style={{ marginBottom: 0 }}>
            <Switch />
          </Form.Item>
          <Typography.Text strong>{t("cleanup.enabled")}</Typography.Text>
        </Space>
        <Space>
          <Form.Item name="dedupe_endpoints" valuePropName="checked" style={{ marginBottom: 0 }}>
            <Switch />
          </Form.Item>
          <Typography.Text strong>{t("cleanup.dedupe")}</Typography.Text>
        </Space>
      </Space>
      <Typography.Paragraph type="secondary" style={{ marginTop: 12 }}>
        {t("cleanup.retentionHint")}
      </Typography.Paragraph>
      <Space>
        <Button type="primary" htmlType="submit" loading={saveMutation.isPending}>
          {t("common.save")}
        </Button>
        <Button
          icon={<PlayCircleOutlined />}
          loading={runMutation.isPending}
          onClick={() => runMutation.mutate()}
        >
          {t("cleanup.runNow")}
        </Button>
      </Space>
    </Form>
  );
}

function BackupTab() {
  const { t } = useI18n();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [content, setContent] = useState("");
  const [mode, setMode] = useState<"merge" | "replace">("merge");
  const [downloading, setDownloading] = useState<"json" | "yaml" | null>(null);

  async function download(format: "json" | "yaml") {
    setDownloading(format);
    try {
      const text = await exportConfigText(format);
      const blob = new Blob([text], {
        type: format === "json" ? "application/json" : "application/yaml"
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `console-config.${format === "yaml" ? "yaml" : "json"}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      void message.error(error instanceof Error ? error.message : t("backup.exportError"));
    } finally {
      setDownloading(null);
    }
  }

  const uploadProps: UploadProps = {
    accept: ".json,.yaml,.yml,application/json,application/yaml",
    showUploadList: false,
    beforeUpload: (file) => {
      void file.text().then((text) => setContent(text));
      return false;
    }
  };

  const importMutation = useMutation({
    mutationFn: () => importConfigText(content, mode),
    onSuccess: (result) => {
      void message.success(
        t("backup.imported", {
          mode: t(`backup.mode.${result.mode}`),
          sourcesCreated: result.sources_created,
          sourcesUpdated: result.sources_updated,
          rulesCreated: result.rules_created,
          rulesUpdated: result.rules_updated
        })
      );
      void queryClient.invalidateQueries({ queryKey: ["sources"] });
      void queryClient.invalidateQueries({ queryKey: ["rules"] });
      void queryClient.invalidateQueries({ queryKey: ["selection"] });
      void queryClient.invalidateQueries({ queryKey: ["cleanup-settings"] });
    },
    onError: (error) => void message.error(error instanceof Error ? error.message : t("backup.importError"))
  });

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
        {t("backup.description")}
      </Typography.Paragraph>
      <Alert type="info" showIcon message={t("backup.secretsNote")} />

      <Space wrap>
        <Button icon={<DownloadOutlined />} loading={downloading === "json"} onClick={() => void download("json")}>
          {t("backup.exportJson")}
        </Button>
        <Button icon={<DownloadOutlined />} loading={downloading === "yaml"} onClick={() => void download("yaml")}>
          {t("backup.exportYaml")}
        </Button>
      </Space>

      <Typography.Title level={5} style={{ marginBottom: 0 }}>{t("backup.importTitle")}</Typography.Title>
      <Typography.Text type="secondary">{t("backup.importHint")}</Typography.Text>
      <Space wrap>
        <Radio.Group
          value={mode}
          onChange={(event) => setMode(event.target.value as "merge" | "replace")}
          options={[
            { value: "merge", label: t("backup.mode.merge") },
            { value: "replace", label: t("backup.mode.replace") }
          ]}
          optionType="button"
        />
        <Upload {...uploadProps}>
          <Button icon={<UploadOutlined />}>{t("backup.chooseFile")}</Button>
        </Upload>
      </Space>
      {mode === "replace" ? <Alert type="warning" showIcon message={t("backup.replaceWarning")} /> : null}
      <Input.TextArea
        rows={8}
        value={content}
        onChange={(event) => setContent(event.target.value)}
        placeholder={t("backup.pastePlaceholder")}
      />
      <Button
        type="primary"
        disabled={!content.trim()}
        loading={importMutation.isPending}
        onClick={() => importMutation.mutate()}
      >
        {t("backup.import")}
      </Button>
    </Space>
  );
}

export function SettingsPage() {
  const { t } = useI18n();
  return (
    <div className="app-section-stack">
      <PageHeader title={t("settings.title")} description={t("settings.description")} />
      <Card size="small">
        <Tabs
          items={[
            { key: "runtime", label: t("settings.tabRuntime"), children: <RuntimeSettingsTab /> },
            { key: "security", label: t("settings.tabSecurity"), children: <SecurityTab /> },
            { key: "cleanup", label: t("settings.tabCleanup"), children: <CleanupTab /> },
            { key: "backup", label: t("settings.tabBackup"), children: <BackupTab /> }
          ]}
        />
      </Card>
    </div>
  );
}
