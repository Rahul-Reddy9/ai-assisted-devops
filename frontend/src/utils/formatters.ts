const COUNT_FORMATTER = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const DECIMAL_FORMATTER = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const RATE_FORMATTER = new Intl.NumberFormat("en-US", { maximumFractionDigits: 3 });

export function isFiniteNumber(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function formatCount(value: number | null | undefined, nullLabel = "Unavailable"): string {
  if (!isFiniteNumber(value)) {
    return nullLabel;
  }
  return COUNT_FORMATTER.format(value);
}

export function formatPercent(
  value: number | null | undefined,
  nullLabel = "Unavailable",
  decimals = 2,
): string {
  if (!isFiniteNumber(value)) {
    return nullLabel;
  }
  return `${value.toFixed(decimals)}%`;
}

export function formatLatencyMs(
  value: number | null | undefined,
  nullLabel = "—",
): string {
  if (!isFiniteNumber(value)) {
    return nullLabel;
  }
  if (value < 1) {
    return `${value.toFixed(2)} ms`;
  }
  return `${DECIMAL_FORMATTER.format(value)} ms`;
}

export function formatDurationSeconds(
  seconds: number | null | undefined,
  nullLabel = "Unavailable",
): string {
  if (!isFiniteNumber(seconds)) {
    return nullLabel;
  }
  if (seconds === 0) {
    return "0 ms";
  }
  if (seconds < 1) {
    return `${(seconds * 1000).toFixed(1)} ms`;
  }
  return `${seconds.toFixed(3)} s`;
}

export function formatUptimeSeconds(
  seconds: number | null | undefined,
  nullLabel = "Unavailable",
): string {
  if (!isFiniteNumber(seconds) || seconds < 0) {
    return nullLabel;
  }
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days > 0) {
    return `${days}d ${hours}h`;
  }
  if (hours > 0) {
    return `${hours}h ${minutes}m`;
  }
  if (minutes > 0) {
    return `${minutes}m ${secs}s`;
  }
  return `${secs}s`;
}

export function formatBytes(
  bytes: number | null | undefined,
  nullLabel = "Unavailable",
): string {
  if (!isFiniteNumber(bytes)) {
    return nullLabel;
  }
  if (bytes === 0) {
    return "0 B";
  }
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let val = bytes;
  let idx = 0;
  while (Math.abs(val) >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  const unit = units[idx] ?? "B";
  return `${idx === 0 ? COUNT_FORMATTER.format(val) : DECIMAL_FORMATTER.format(val)} ${unit}`;
}

export function formatMetricValueWithUnit(
  value: number | null | undefined,
  unit: string,
  nullLabel = "Unavailable",
): string {
  if (!isFiniteNumber(value)) {
    return nullLabel;
  }
  switch (unit) {
    case "percent":
      return formatPercent(value, nullLabel, 2);
    case "bytes":
      return formatBytes(value, nullLabel);
    case "seconds":
      return formatDurationSeconds(value, nullLabel);
    case "req/s":
    case "ops/s":
    case "events/s":
      return `${RATE_FORMATTER.format(value)} ${unit}`;
    case "count":
      return COUNT_FORMATTER.format(value);
    default:
      return `${RATE_FORMATTER.format(value)} ${unit}`.trim();
  }
}

export function formatTimestamp(isoTimestamp: string | null | undefined, fallback = "—"): string {
  if (!isoTimestamp) {
    return fallback;
  }
  const parsed = new Date(isoTimestamp);
  if (Number.isNaN(parsed.getTime())) {
    return isoTimestamp;
  }
  return parsed.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatTimestampWithDate(
  isoTimestamp: string | null | undefined,
  fallback = "—",
): string {
  if (!isoTimestamp) {
    return fallback;
  }
  const parsed = new Date(isoTimestamp);
  if (Number.isNaN(parsed.getTime())) {
    return isoTimestamp;
  }
  return parsed.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function safeHttpUrl(rawUrl: string | null | undefined): string | null {
  if (!rawUrl || typeof rawUrl !== "string") {
    return null;
  }
  try {
    const parsed = new URL(rawUrl.trim());
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}
