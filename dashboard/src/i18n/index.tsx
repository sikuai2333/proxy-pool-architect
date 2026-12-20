import { createContext, useContext, useMemo, type ReactNode } from "react";

import { ApiError } from "../api/http";
import { useUiStore } from "../stores/ui";
import {
  localeByLanguage,
  resources,
  type Language,
  type TranslationKey
} from "./translations";

export type { Language, TranslationKey } from "./translations";
export { languages, languageLabels } from "./translations";

interface TranslationValues {
  [key: string]: string | number | undefined | null;
}

interface I18nContextValue {
  language: Language;
  locale: string;
  t: (key: TranslationKey, values?: TranslationValues) => string;
  formatNumber: (value: number) => string;
  formatDateTime: (value?: string | null) => string;
  formatLatency: (value: number | null | undefined) => string;
  formatPercent: (value: number | null | undefined) => string;
  formatError: (error: unknown) => string;
}

function interpolate(template: string, values?: TranslationValues): string {
  if (!values) {
    return template;
  }
  return template.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, key: string) => {
    const value = values[key];
    return value === undefined || value === null ? match : String(value);
  });
}

const I18nContext = createContext<I18nContextValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const language = useUiStore((state) => state.language);

  const value = useMemo<I18nContextValue>(() => {
    const bundle = resources[language];
    const locale = localeByLanguage[language];

    function t(key: TranslationKey, values?: TranslationValues): string {
      return interpolate(bundle[key] ?? key, values);
    }

    function formatNumber(value: number): string {
      return new Intl.NumberFormat(locale).format(value);
    }

    function formatDateTime(value?: string | null): string {
      if (!value) {
        return "—";
      }
      const date = new Date(value);
      if (Number.isNaN(date.getTime())) {
        return "—";
      }
      return new Intl.DateTimeFormat(locale, {
        month: "short",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit"
      }).format(date);
    }

    function formatLatency(value: number | null | undefined): string {
      return value === null || value === undefined ? "—" : `${formatNumber(value)} ms`;
    }

    function formatPercent(value: number | null | undefined): string {
      return value === null || value === undefined ? "—" : `${Math.round(value * 100)}%`;
    }

    function formatError(error: unknown): string {
      if (error instanceof ApiError) {
        if (error.code === "timeout") {
          return t("error.timeout");
        }
        if (error.code === "network") {
          return t("error.network");
        }
        if (error.status === 401) {
          return t("error.unauthorized");
        }
        if (error.status === 403) {
          return t("error.forbidden");
        }
        if (error.status === 404) {
          return t("error.notFound");
        }
        if (error.status === 429) {
          return t("error.rateLimited");
        }
        if (error.status >= 500) {
          return t("error.server");
        }
        if (error.detail) {
          return error.detail;
        }
      }
      if (error instanceof Error && error.message) {
        return error.message;
      }
      return t("error.unknown");
    }

    return {
      language,
      locale,
      t,
      formatNumber,
      formatDateTime,
      formatLatency,
      formatPercent,
      formatError
    };
  }, [language]);

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  const value = useContext(I18nContext);
  if (!value) {
    throw new Error("useI18n must be used within I18nProvider");
  }
  return value;
}
