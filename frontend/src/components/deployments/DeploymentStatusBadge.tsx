import { Badge, type BadgeVariant } from "../ui/Badge";

export function isValidHttpsUrl(raw: string | null | undefined): raw is string {
  if (!raw || typeof raw !== "string") {
    return false;
  }
  try {
    const parsed = new URL(raw.trim());
    return parsed.protocol === "https:" && parsed.hostname.length > 0;
  } catch {
    return false;
  }
}

export function statusBadgeVariant(value: string | null | undefined): BadgeVariant {
  const normalized = (value || "").trim().toLowerCase();
  if (normalized === "success" || normalized === "healthy" || normalized === "completed") {
    return "success";
  }
  if (
    normalized === "failure" ||
    normalized === "failed" ||
    normalized === "cancelled" ||
    normalized === "timed_out" ||
    normalized === "unhealthy"
  ) {
    return "danger";
  }
  if (
    normalized === "in_progress" ||
    normalized === "running" ||
    normalized === "queued" ||
    normalized === "pending" ||
    normalized === "degraded"
  ) {
    return "warning";
  }
  return "neutral";
}

export function DeploymentStatusBadge({
  status,
  conclusion,
}: {
  status: string | null | undefined;
  conclusion?: string | null;
}) {
  const label = conclusion || status || "unknown";
  return <Badge variant={statusBadgeVariant(label)}>{label}</Badge>;
}
