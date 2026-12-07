import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  Eye,
  Info,
  Lock,
  Search,
  ShieldAlert,
} from "lucide-react";
import type {
  IncidentSeverity,
  IncidentStatus,
  RecommendationRiskLevel,
} from "../../types/api";
import { Badge, type BadgeVariant } from "../ui/Badge";
import { formatIncidentSeverityLabel, formatIncidentStatusLabel } from "./incidentLabels";

const SEVERITY_CONFIG: Record<
  IncidentSeverity,
  { variant: BadgeVariant; Icon: typeof Info }
> = {
  CRITICAL: { variant: "danger", Icon: AlertOctagon },
  HIGH: { variant: "warning", Icon: AlertTriangle },
  MEDIUM: { variant: "accent", Icon: ShieldAlert },
  LOW: { variant: "neutral", Icon: Info },
  INFO: { variant: "neutral", Icon: Info },
};

const STATUS_CONFIG: Record<
  IncidentStatus,
  { variant: BadgeVariant; Icon: typeof Search }
> = {
  DETECTED: { variant: "warning", Icon: AlertTriangle },
  CORRELATED: { variant: "warning", Icon: AlertTriangle },
  INVESTIGATING: { variant: "accent", Icon: Search },
  ANALYZED: { variant: "accent", Icon: Eye },
  RESOLVED: { variant: "success", Icon: CheckCircle2 },
  CLOSED: { variant: "neutral", Icon: Lock },
};

const RISK_CONFIG: Record<RecommendationRiskLevel, { label: string; variant: BadgeVariant }> = {
  SAFE: { label: "Safe", variant: "success" },
  MODERATE: { label: "Moderate Risk", variant: "warning" },
  DANGEROUS: { label: "High Risk", variant: "danger" },
};

export function IncidentSeverityBadge({ severity }: { severity: IncidentSeverity }) {
  const cfg = SEVERITY_CONFIG[severity];
  const { Icon } = cfg;
  return (
    <Badge variant={cfg.variant}>
      <Icon className="mr-1 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span>{formatIncidentSeverityLabel(severity)}</span>
    </Badge>
  );
}

export function IncidentStatusBadge({ status }: { status: IncidentStatus }) {
  const cfg = STATUS_CONFIG[status];
  const { Icon } = cfg;
  return (
    <Badge variant={cfg.variant}>
      <Icon className="mr-1 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span>{formatIncidentStatusLabel(status)}</span>
    </Badge>
  );
}

export function IncidentRiskBadge({ risk }: { risk: RecommendationRiskLevel }) {
  const cfg = RISK_CONFIG[risk];
  return <Badge variant={cfg.variant}>{cfg.label}</Badge>;
}
