import type { UserProfile } from "./api";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated" | "error";

export interface AuthenticatedSession {
  user: UserProfile;
  csrfToken: string;
  expiresAt: string;
}

export interface AuthState {
  status: AuthStatus;
  session: AuthenticatedSession | null;
  bootstrapError: string | null;
  logoutNotice: string | null;
}
