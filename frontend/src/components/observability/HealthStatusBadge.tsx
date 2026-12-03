import { AlertTriangle, CheckCircle2, HelpCircle, MinusCircle, XCircle } from "lucide-react";
import type { ComponentHealthStatus } from "../../types/api";
import { Badge, type BadgeVariant } from "../ui/Badge";

type HealthLikeStatus = ComponentHealthStatus | string;

interface StatusVisualConfig {
  label: string;
  variant: BadgeVariant;
  Icon: typeof CheckCircle2;
}

const STATUS_MAP: Record<string, StatusVisualConfig> = {
  healthy: {
    label: "Healthy",
    variant: "success",
    Icon: CheckCircle2,
  },
  up: {
    label: "Up",
    variant: "success",
    Icon: CheckCircle2,
  },
  ready: {
    label: "Ready",
    variant: "success",
    Icon: CheckCircle2,
  },
  degraded: {
    label: "Degraded",
    variant: "warning",
    Icon: AlertTriangle,
  },
  unavailable: {
    label: "Unavailable",
    variant: "danger",
    Icon: XCircle,
  },
  down: {
    label: "Down",
    variant: "danger",
    Icon: XCircle,
  },
  unhealthy: {
    label: "Unhealthy",
    variant: "danger",
    Icon: XCircle,
  },
  not_configured: {
    label: "Not configured",
    variant: "neutral",
    Icon: MinusCircle,
  },
  unknown: {
    label: "Unknown",
    variant: "warning",
    Icon: HelpCircle,
  },
};

export function HealthStatusBadge({
  status,
  className,
}: {
  status: HealthLikeStatus;
  className?: string;
}) {
  const normalized = status.trim().toLowerCase();
  const config = STATUS_MAP[normalized] ?? {
    label: status || "Unknown",
    variant: "warning" as BadgeVariant,
    Icon: HelpCircle,
  };
  const { Icon } = config;

  return (
    <Badge variant={config.variant} className={className}>
      <Icon className="mr-1 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span>{config.label}</span>
    </Badge>
  );
}
