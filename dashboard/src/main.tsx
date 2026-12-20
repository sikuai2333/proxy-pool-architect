import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { App as AntApp, ConfigProvider, theme as antdTheme } from "antd";
import enUS from "antd/locale/en_US";
import zhCN from "antd/locale/zh_CN";
import { useEffect } from "react";
import ReactDOM from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";

import { setUnauthorizedHandler } from "./api/http";
import { I18nProvider } from "./i18n";
import { appRoutes } from "./router";
import { useAuthStore } from "./stores/auth";
import { useUiStore } from "./stores/ui";
import "./styles.css";

const router = createBrowserRouter(appRoutes, { basename: "/console" });

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
      staleTime: 10_000
    },
    mutations: {
      retry: 0
    }
  }
});

setUnauthorizedHandler(() => {
  queryClient.clear();
  useAuthStore.getState().clear();
  if (window.location.pathname !== "/") {
    window.location.replace("/");
  }
});

function Root() {
  const themeMode = useUiStore((state) => state.theme);
  const language = useUiStore((state) => state.language);

  useEffect(() => {
    document.documentElement.dataset.theme = themeMode;
    document.documentElement.lang = language === "zh-CN" ? "zh-CN" : "en";
  }, [themeMode, language]);

  return (
    <ConfigProvider
      locale={language === "zh-CN" ? zhCN : enUS}
      theme={{
        algorithm: themeMode === "dark" ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
        token: {
          colorPrimary: "#3b6ff5",
          borderRadius: 8
        }
      }}
    >
      <AntApp>
        <I18nProvider>
          <QueryClientProvider client={queryClient}>
            <RouterProvider router={router} />
          </QueryClientProvider>
        </I18nProvider>
      </AntApp>
    </ConfigProvider>
  );
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <Root />
);
