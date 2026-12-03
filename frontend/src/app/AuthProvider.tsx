import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { configureApiClientAuth } from "../services/apiClient";
import {
  fetchCurrentSession,
  loginWithCredentials,
  logoutCurrentSession,
} from "../services/authApi";
import type { LoginRequest } from "../types/api";
import type { AuthState } from "../types/auth";
import { ApiClientError, formatApiErrorMessage } from "../utils/errors";
import { AuthContext, type AuthContextValue } from "./authContext";

const INITIAL_AUTH_STATE: AuthState = {
  status: "loading",
  session: null,
  bootstrapError: null,
  logoutNotice: null,
};

const SERVER_LOGOUT_NOTICE =
  "Local session cleared, but the server could not confirm session revocation. Sign in again once connected or close this browser window.";

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>(INITIAL_AUTH_STATE);
  const csrfTokenRef = useRef<string | null>(null);

  const applyAuthenticated = useCallback(
    (payload: {
      user: NonNullable<AuthState["session"]>["user"];
      csrf_token: string;
      expires_at: string;
    }) => {
      csrfTokenRef.current = payload.csrf_token;
      setState({
        status: "authenticated",
        session: {
          user: payload.user,
          csrfToken: payload.csrf_token,
          expiresAt: payload.expires_at,
        },
        bootstrapError: null,
        logoutNotice: null,
      });
    },
    [],
  );

  const clearSession = useCallback((logoutNotice: string | null = null) => {
    csrfTokenRef.current = null;
    setState({
      status: "unauthenticated",
      session: null,
      bootstrapError: null,
      logoutNotice,
    });
  }, []);

  useEffect(() => {
    configureApiClientAuth({
      getCsrfToken: () => csrfTokenRef.current,
      onUnauthorized: () => clearSession(null),
    });
  }, [clearSession]);

  const hydrateSession = useCallback(
    async (signal?: AbortSignal) => {
      setState((prev) => ({
        status: "loading",
        session: prev.session,
        bootstrapError: null,
        logoutNotice: null,
      }));
      try {
        const me = await fetchCurrentSession(signal);
        if (!signal?.aborted) {
          applyAuthenticated(me);
        }
      } catch (err) {
        if (signal?.aborted || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        if (err instanceof ApiClientError && err.status === 401) {
          clearSession(null);
          return;
        }
        const formatted = formatApiErrorMessage(err);
        csrfTokenRef.current = null;
        setState({
          status: "error",
          session: null,
          bootstrapError: formatted.message,
          logoutNotice: null,
        });
      }
    },
    [applyAuthenticated, clearSession],
  );

  useEffect(() => {
    const controller = new AbortController();
    void hydrateSession(controller.signal);
    return () => controller.abort();
  }, [hydrateSession]);

  const login = useCallback(
    async (credentials: LoginRequest) => {
      const response = await loginWithCredentials(credentials);
      applyAuthenticated(response);
    },
    [applyAuthenticated],
  );

  const logout = useCallback(async () => {
    let notice: string | null = null;
    try {
      await logoutCurrentSession();
    } catch (err) {
      if (!(err instanceof ApiClientError && err.status === 401)) {
        notice = SERVER_LOGOUT_NOTICE;
      }
    } finally {
      // Never retain session/CSRF material for retries if logout fails.
      clearSession(notice);
    }
  }, [clearSession]);

  const retryBootstrap = useCallback(async () => {
    await hydrateSession();
  }, [hydrateSession]);

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      logout,
      retryBootstrap,
    }),
    [state, login, logout, retryBootstrap],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
