import { Button, Result, Spin } from "antd";
import { useEffect, type ReactNode } from "react";
import { Navigate, Outlet, type RouteObject } from "react-router-dom";

import { useI18n } from "./i18n";
import { AdminLayout } from "./layouts/AdminLayout";
import { ApiKeysPage } from "./pages/ApiKeysPage";
import { DocPage } from "./pages/DocPage";
import { GeoPage } from "./pages/GeoPage";
import { LogsPage } from "./pages/LogsPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { OverviewPage } from "./pages/OverviewPage";
import { ProvidersPage } from "./pages/ProvidersPage";
import { ProxiesPage } from "./pages/ProxiesPage";
import { RulesPage } from "./pages/RulesPage";
import { SettingsPage } from "./pages/SettingsPage";
import { ValidationPage } from "./pages/ValidationPage";
import { useAuthStore } from "./stores/auth";

function centered(node: ReactNode) {
  return (
    <div style={{ minHeight: "100vh", display: "flex", alignItems: "center", justifyContent: "center" }}>
      {node}
    </div>
  );
}

function RequireAuth() {
  const { t } = useI18n();
  const status = useAuthStore((state) => state.status);
  const loading = useAuthStore((state) => state.loading);
  const error = useAuthStore((state) => state.error);
  const load = useAuthStore((state) => state.load);

  useEffect(() => {
    if (!status && !loading && !error) {
      void load();
      return;
    }
    if (status && !status.authenticated) {
      window.location.replace("/");
    }
  }, [status, loading, error, load]);

  if (error && !status) {
    return centered(
      <Result
        status="warning"
        title={t("error.sessionTitle")}
        subTitle={t("error.sessionDescription")}
        extra={
          <Button type="primary" onClick={() => void load()}>
            {t("common.retry")}
          </Button>
        }
      />
    );
  }

  if (!status?.authenticated) {
    return centered(
      <div style={{ textAlign: "center" }}>
        <Spin size="large" />
        <div style={{ marginTop: 12 }}>{t("common.loading")}</div>
      </div>
    );
  }

  return <Outlet />;
}

export const appRoutes: RouteObject[] = [
  {
    path: "/",
    element: <RequireAuth />,
    children: [
      {
        element: <AdminLayout />,
        children: [
          { index: true, element: <Navigate to="/overview" replace /> },
          { path: "overview", element: <OverviewPage /> },
          { path: "proxies", element: <ProxiesPage /> },
          { path: "providers", element: <ProvidersPage /> },
          { path: "rules", element: <RulesPage /> },
          { path: "apikeys", element: <ApiKeysPage /> },
          { path: "geo", element: <GeoPage /> },
          { path: "validation", element: <ValidationPage /> },
          { path: "logs", element: <LogsPage /> },
          { path: "settings", element: <SettingsPage /> },
          { path: "doc", element: <DocPage /> },
          { path: "*", element: <NotFoundPage /> }
        ]
      }
    ]
  }
];
