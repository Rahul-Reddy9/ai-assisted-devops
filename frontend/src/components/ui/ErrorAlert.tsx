import { AlertCircle } from "lucide-react";
import { cn } from "../../utils/cn";

export function ErrorAlert({
  title = "Error",
  message,
  code,
  requestId,
  className,
}: {
  title?: string;
  message: string;
  code?: string | null;
  requestId?: string | null;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        "flex items-start gap-3 rounded-md border border-rose-500/40 bg-rose-950/40 p-3.5 text-sm text-rose-100",
        className,
      )}
    >
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="font-medium text-rose-100">{title}</p>
        <p className="text-rose-200/90">{message}</p>
        {(code || requestId) && (
          <p className="font-mono text-xs text-rose-300/80">
            {code ? `Code: ${code}` : ""}
            {code && requestId ? " · " : ""}
            {requestId ? `Request ID: ${requestId}` : ""}
          </p>
        )}
      </div>
    </div>
  );
}
