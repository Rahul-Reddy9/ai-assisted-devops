import { Navigate, Outlet, useLocation } from "react-router-dom";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { ErrorAlert } from "../components/ui/ErrorAlert";
import { useAuth } from "../hooks/useAuth";

export function ProtectedRoute() {
  const { status, bootstrapError, retryBootstrap } = useAuth();
  const location = useLocation();

  if (status === "loading") {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-slate-950 p-6">
        <progress aria-label="Verifying session" className="h-1.5 w-48 overflow-hidden rounded-full accent-indigo-500" />
        <p className="text-sm text-slate-400">Verifying dashboard session...</p>
      </div>
    );
  }

  if (status === "error") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-6">
        <Card className="w-full max-w-lg space-y-4 p-6">
          <ErrorAlert
            title="Unable to verify session"
            message={bootstrapError ?? "Backend service is unavailable."}
          />
          <div className="flex flex-wrap gap-3">
            <Button variant="primary" onClick={() => void retryBootstrap()}>
              Retry connection
            </Button>
          </div>
        </Card>
      </div>
    );
  }

  if (status === "unauthenticated") {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }

  return <Outlet />;
}
