import { create } from "zustand";

import { fetchSession } from "../api/endpoints";
import type { AuthSessionStatus } from "../types";

interface AuthState {
  status: AuthSessionStatus | null;
  loading: boolean;
  error: string | null;
  load: () => Promise<AuthSessionStatus | null>;
  setStatus: (status: AuthSessionStatus) => void;
  clear: () => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  status: null,
  loading: false,
  error: null,

  async load() {
    set({ loading: true, error: null });
    try {
      const status = await fetchSession();
      if (!status.authenticated) {
        // The admin console is session-protected; send the browser to the login page.
        set({ status, loading: false });
        window.location.replace("/");
        return status;
      }
      set({ status, loading: false });
      return status;
    } catch (error) {
      set({
        loading: false,
        error: error instanceof Error ? error.message : "session error"
      });
      return null;
    }
  },

  setStatus(status) {
    set({ status, loading: false, error: null });
  },

  clear() {
    set({ status: null, loading: false, error: null });
  }
}));
