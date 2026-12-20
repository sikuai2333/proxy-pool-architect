import {
  ApiOutlined,
  BookOutlined,
  CloudDownloadOutlined,
  DashboardOutlined,
  EnvironmentOutlined,
  FileTextOutlined,
  FilterOutlined,
  GlobalOutlined,
  KeyOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  MoonOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  SunOutlined,
  UserOutlined
} from "@ant-design/icons";
import { useQueryClient } from "@tanstack/react-query";
import {
  App,
  Avatar,
  Button,
  Dropdown,
  Layout,
  Menu,
  Space,
  Tooltip,
  theme as antdTheme
} from "antd";
import { useState, type ReactNode } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";

import { logout } from "../api/endpoints";
import { useI18n, type TranslationKey } from "../i18n";
import { useAuthStore } from "../stores/auth";
import { useUiStore } from "../stores/ui";

const { Header, Sider, Content } = Layout;

interface NavEntry {
  key: string;
  labelKey: TranslationKey;
  icon: ReactNode;
}

const NAV_ITEMS: NavEntry[] = [
  { key: "overview", labelKey: "nav.overview", icon: <DashboardOutlined /> },
  { key: "proxies", labelKey: "nav.proxies", icon: <GlobalOutlined /> },
  { key: "providers", labelKey: "nav.providers", icon: <CloudDownloadOutlined /> },
  { key: "rules", labelKey: "nav.rules", icon: <FilterOutlined /> },
  { key: "apikeys", labelKey: "nav.apiKeys", icon: <KeyOutlined /> },
  { key: "geo", labelKey: "nav.geo", icon: <EnvironmentOutlined /> },
  { key: "validation", labelKey: "nav.validation", icon: <SafetyCertificateOutlined /> },
  { key: "logs", labelKey: "nav.logs", icon: <FileTextOutlined /> },
  { key: "settings", labelKey: "nav.settings", icon: <SettingOutlined /> },
  { key: "doc", labelKey: "nav.doc", icon: <BookOutlined /> }
];

export function AdminLayout() {
  const { t, language } = useI18n();
  const { token } = antdTheme.useToken();
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const themeMode = useUiStore((state) => state.theme);
  const toggleTheme = useUiStore((state) => state.toggleTheme);
  const setLanguage = useUiStore((state) => state.setLanguage);
  const authStatus = useAuthStore((state) => state.status);

  const normalizedPath = location.pathname.replace(/^\/console(?=\/|$)/, "") || "/";
  const selectedKey = NAV_ITEMS.find((item) => normalizedPath.startsWith(`/${item.key}`))?.key
    ?? "overview";

  async function handleLogout() {
    if (loggingOut) {
      return;
    }
    setLoggingOut(true);
    try {
      await logout();
    } catch {
      void message.warning(t("auth.logoutWarning"));
    } finally {
      queryClient.clear();
      useAuthStore.getState().clear();
      window.location.replace("/");
    }
  }

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Sider
        theme={themeMode === "dark" ? "dark" : "light"}
        collapsible
        collapsed={collapsed}
        trigger={null}
        breakpoint="lg"
        collapsedWidth={0}
        onBreakpoint={(broken) => setCollapsed(broken)}
        width={216}
        style={{ borderInlineEnd: `1px solid ${token.colorBorderSecondary}` }}
      >
        <div className="app-sider-brand">
          <ApiOutlined style={{ color: token.colorPrimary, fontSize: 20 }} />
          <span>{t("app.brand")}</span>
        </div>
        <Menu
          mode="inline"
          theme={themeMode === "dark" ? "dark" : "light"}
          selectedKeys={[selectedKey]}
          items={NAV_ITEMS.map((item) => ({
            key: item.key,
            icon: item.icon,
            label: t(item.labelKey)
          }))}
          onClick={({ key }) => {
            navigate(`/${key}`);
            if (window.innerWidth < 992) {
              setCollapsed(true);
            }
          }}
          style={{ borderInlineEnd: "none" }}
        />
      </Sider>
      <Layout>
        <Header
          style={{
            height: 56,
            lineHeight: "56px",
            padding: "0 16px",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            background: token.colorBgContainer,
            borderBottom: `1px solid ${token.colorBorderSecondary}`
          }}
        >
          <Button
            type="text"
            aria-label={collapsed ? t("nav.expand") : t("nav.collapse")}
            icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
            onClick={() => setCollapsed((value) => !value)}
          />
          <Space size={4}>
            <Tooltip title={t("app.language")}>
              <Button
                type="text"
                onClick={() => setLanguage(language === "zh-CN" ? "en" : "zh-CN")}
              >
                {language === "zh-CN" ? "EN" : "中文"}
              </Button>
            </Tooltip>
            <Tooltip title={t("app.theme")}>
              <Button
                type="text"
                aria-label={t("app.theme")}
                icon={themeMode === "dark" ? <SunOutlined /> : <MoonOutlined />}
                onClick={toggleTheme}
              />
            </Tooltip>
            <Dropdown
              trigger={["click"]}
              menu={{
                items: [
                  {
                    key: "logout",
                    icon: <LogoutOutlined />,
                    label: t("auth.logout"),
                    danger: true,
                    disabled: loggingOut,
                    onClick: () => void handleLogout()
                  }
                ]
              }}
            >
              <Button type="text" style={{ paddingInline: 8 }}>
                <Space size={8}>
                  <Avatar size={26} icon={<UserOutlined />} />
                  <span>{authStatus?.username ?? t("auth.adminFallback")}</span>
                </Space>
              </Button>
            </Dropdown>
          </Space>
        </Header>
        <Content className="app-content">
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
}
