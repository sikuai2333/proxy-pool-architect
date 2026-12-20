import { create } from "zustand";

export type ThemeMode = "light" | "dark";
export type Language = "zh-CN" | "en";

const THEME_KEY = "console-theme";
const LANGUAGE_KEY = "console-language";

function initialTheme(): ThemeMode {
  if (typeof window === "undefined") {
    return "dark";
  }
  const stored = window.localStorage.getItem(THEME_KEY);
  return stored === "light" ? "light" : "dark";
}

function initialLanguage(): Language {
  if (typeof window === "undefined") {
    return "zh-CN";
  }
  const stored = window.localStorage.getItem(LANGUAGE_KEY);
  if (stored === "zh-CN" || stored === "en") {
    return stored;
  }
  return navigator.language.toLowerCase().startsWith("zh") ? "zh-CN" : "en";
}

interface UiState {
  theme: ThemeMode;
  language: Language;
  setTheme: (theme: ThemeMode) => void;
  toggleTheme: () => void;
  setLanguage: (language: Language) => void;
}

export const useUiStore = create<UiState>((set) => ({
  theme: initialTheme(),
  language: initialLanguage(),
  setTheme(theme) {
    if (typeof window !== "undefined") {
      window.localStorage.setItem(THEME_KEY, theme);
    }
    set({ theme });
  },
  toggleTheme() {
    set((state) => {
      const next: ThemeMode = state.theme === "dark" ? "light" : "dark";
      if (typeof window !== "undefined") {
        window.localStorage.setItem(THEME_KEY, next);
      }
      return { theme: next };
    });
  },
  setLanguage(language) {
    if (typeof window !== "undefined") {
      window.localStorage.setItem(LANGUAGE_KEY, language);
    }
    set({ language });
  }
}));
