import { ShieldCheck } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { ErrorAlert } from "../components/ui/ErrorAlert";
import { useAuth } from "../hooks/useAuth";
import { formatApiErrorMessage } from "../utils/errors";

interface LocationState {
  from?: { pathname?: string; search?: string; hash?: string };
}

function resolveSafeRedirect(state: unknown): string {
  const rawFrom = (state as LocationState | null)?.from;
  const pathname = rawFrom?.pathname;
  if (
    typeof pathname === "string" &&
    pathname.startsWith("/") &&
    !pathname.startsWith("//") &&
    pathname !== "/login"
  ) {
    return `${pathname}${rawFrom?.search ?? ""}${rawFrom?.hash ?? ""}`;
  }
  return "/overview";
}

export function LoginPage() {
  const { status, logoutNotice, login } = useAuth();
  const location = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorInfo, setErrorInfo] = useState<{
    title: string;
    message: string;
    code: string | null;
    requestId: string | null;
  } | null>(null);

  useEffect(() => {
    return () => {
      setPassword("");
    };
  }, []);

  if (status === "authenticated") {
    return <Navigate to={resolveSafeRedirect(location.state)} replace />;
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmedUser = username.trim();
    if (!trimmedUser || !password) {
      setErrorInfo({
        title: "Missing credentials",
        message: "Enter both your dashboard username and password.",
        code: "VALIDATION_ERROR",
        requestId: null,
      });
      return;
    }

    setSubmitting(true);
    setErrorInfo(null);
    const submittedPassword = password;
    setPassword("");

    try {
      await login({ username: trimmedUser, password: submittedPassword });
    } catch (err) {
      setErrorInfo(formatApiErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-950 p-4 sm:p-6">
      <div className="w-full max-w-md space-y-6">
        <div className="flex flex-col items-center gap-3 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-lg bg-indigo-600 text-white shadow-sm">
            <ShieldCheck className="h-6 w-6" aria-hidden="true" />
          </div>
          <div className="space-y-1">
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">
              DevOps AI Dashboard
            </h1>
            <p className="text-sm text-slate-400">
              Sign in with your platform account to continue.
            </p>
          </div>
        </div>

        <Card className="p-6">
          <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
            {errorInfo ? (
              <ErrorAlert
                title={errorInfo.title}
                message={errorInfo.message}
                code={errorInfo.code}
                requestId={errorInfo.requestId}
              />
            ) : (
              logoutNotice && (
                <div
                  role="status"
                  className="rounded-md border border-amber-500/40 bg-amber-950/30 p-3 text-xs leading-relaxed text-amber-100"
                >
                  {logoutNotice}
                </div>
              )
            )}

            <div className="space-y-1.5">
              <label htmlFor="username" className="block text-sm font-medium text-slate-200">
                Username
              </label>
              <input
                id="username"
                name="username"
                type="text"
                autoComplete="username"
                autoCorrect="off"
                autoCapitalize="none"
                spellCheck={false}
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-indigo-500"
                disabled={submitting}
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="password" className="block text-sm font-medium text-slate-200">
                Password
              </label>
              <p id="password-hint" className="text-xs text-slate-400">
                Sessions use an HttpOnly cookie with in-memory CSRF protection.
              </p>
              <input
                id="password"
                name="password"
                type="password"
                autoComplete="current-password"
                aria-describedby="password-hint"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-indigo-500"
                disabled={submitting}
              />
            </div>

            <Button
              type="submit"
              variant="primary"
              isLoading={submitting || status === "loading"}
              className="w-full"
            >
              {submitting ? "Signing in..." : "Sign in"}
            </Button>
          </form>
        </Card>
      </div>
    </main>
  );
}
