import { createContext } from "react";
import type { LoginRequest } from "../types/api";
import type { AuthState } from "../types/auth";

export interface AuthContextValue extends AuthState {
  login: (credentials: LoginRequest) => Promise<void>;
  logout: () => Promise<void>;
  retryBootstrap: () => Promise<void>;
}

export const AuthContext = createContext<AuthContextValue | null>(null);
