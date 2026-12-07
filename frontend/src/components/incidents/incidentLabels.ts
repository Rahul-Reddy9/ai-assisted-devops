import type {
  IncidentCategory,
  IncidentSeverity,
  IncidentSource,
  IncidentStatus,
} from "../../types/api";

export const CATEGORY_LABELS: Record<IncidentCategory, string> = {
  INFRASTRUCTURE: "Infrastructure",
  CONTAINER: "Container",
  APPLICATION: "Application",
  NETWORK: "Network",
  PROVIDER: "Provider",
  UNKNOWN: "Unknown",
};

export const SOURCE_LABELS: Record<IncidentSource, string> = {
  LOGS: "Logs",
  METRICS: "Metrics",
  HEALTH_PROBE: "Health Probe",
  DOCKER: "Docker",
  KUBERNETES: "Kubernetes",
  MANUAL: "Manual",
};

const STATUS_LABELS: Record<IncidentStatus, string> = {
  DETECTED: "Detected",
  CORRELATED: "Correlated",
  INVESTIGATING: "Investigating",
  ANALYZED: "Analyzed",
  RESOLVED: "Resolved",
  CLOSED: "Closed",
};

const SEVERITY_LABELS: Record<IncidentSeverity, string> = {
  CRITICAL: "Critical",
  HIGH: "High",
  MEDIUM: "Medium",
  LOW: "Low",
  INFO: "Info",
};

export function formatIncidentStatusLabel(status: IncidentStatus): string {
  return STATUS_LABELS[status];
}

export function formatIncidentSeverityLabel(severity: IncidentSeverity): string {
  return SEVERITY_LABELS[severity];
}

export function isoToDatetimeLocalValue(iso: string): string {
  if (!iso) {
    return "";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
