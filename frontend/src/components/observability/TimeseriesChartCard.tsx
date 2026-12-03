import { LineChart, Table2 } from "lucide-react";
import { useMemo, useState } from "react";
import {
  TIMESERIES_METRICS,
  TIMESERIES_WINDOWS,
} from "../../services/observabilityApi";
import type {
  MetricsTimeseriesResponse,
  TimeseriesMetricKey,
  TimeseriesWindow,
} from "../../types/api";
import {
  formatMetricValueWithUnit,
  formatTimestamp,
  formatTimestampWithDate,
  isFiniteNumber,
} from "../../utils/formatters";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

interface TimeseriesChartCardProps {
  data: MetricsTimeseriesResponse | null;
  selectedMetric: TimeseriesMetricKey;
  selectedWindow: TimeseriesWindow;
  onMetricChange: (metric: TimeseriesMetricKey) => void;
  onWindowChange: (window: TimeseriesWindow) => void;
  loading: boolean;
  error: {
    title: string;
    message: string;
    code: string | null;
    requestId: string | null;
  } | null;
}

const SERIES_COLORS = [
  "#818cf8",
  "#34d399",
  "#fbbf24",
  "#38bdf8",
  "#f472b6",
  "#a78bfa",
  "#fb7185",
  "#2dd4bf",
] as const;

const CHART_WIDTH = 720;
const CHART_HEIGHT = 260;
const PADDING = { top: 20, right: 20, bottom: 36, left: 68 };

interface PlottedPoint {
  x: number;
  y: number;
  timestamp: string;
  value: number;
}

interface ChartSeriesGeometry {
  label: string;
  color: string;
  segments: PlottedPoint[][];
  validCount: number;
  latestValue: number | null;
}

function buildStepPath(segment: PlottedPoint[]): string {
  return segment
    .map((pt, index) => `${index === 0 ? "M" : "L"} ${pt.x.toFixed(2)} ${pt.y.toFixed(2)}`)
    .join(" ");
}

export function TimeseriesChartCard({
  data,
  selectedMetric,
  selectedWindow,
  onMetricChange,
  onWindowChange,
  loading,
  error,
}: TimeseriesChartCardProps) {
  const [showTable, setShowTable] = useState(true);

  const selectedSpec = useMemo(
    () => TIMESERIES_METRICS.find((item) => item.key === selectedMetric) ?? TIMESERIES_METRICS[0],
    [selectedMetric],
  );

  const chartModel = useMemo(() => {
    if (!data || !data.available || data.series.length === 0) {
      return null;
    }

    const parsedTimes: number[] = [];
    const numericValues: number[] = [];

    for (const s of data.series) {
      for (const p of s.points) {
        const ms = Date.parse(p.timestamp);
        if (Number.isFinite(ms)) {
          parsedTimes.push(ms);
        }
        if (isFiniteNumber(p.value)) {
          numericValues.push(p.value);
        }
      }
    }

    if (parsedTimes.length === 0 || numericValues.length === 0) {
      return null;
    }

    const minTime = Math.min(...parsedTimes);
    const maxTime = Math.max(...parsedTimes);
    const rawMinVal = Math.min(...numericValues);
    const rawMaxVal = Math.max(...numericValues);

    let yMin = rawMinVal;
    let yMax = rawMaxVal;
    if (yMin === yMax) {
      if (yMin === 0) {
        yMin = 0;
        yMax = 1;
      } else {
        const pad = Math.abs(yMin) * 0.1 || 1;
        yMin = Math.max(0, yMin - pad);
        yMax = rawMaxVal + pad;
      }
    } else {
      const span = yMax - yMin;
      yMin = rawMinVal >= 0 ? Math.max(0, rawMinVal - span * 0.05) : rawMinVal - span * 0.05;
      yMax = rawMaxVal + span * 0.08;
    }

    const innerWidth = CHART_WIDTH - PADDING.left - PADDING.right;
    const innerHeight = CHART_HEIGHT - PADDING.top - PADDING.bottom;
    const timeSpan = maxTime - minTime;
    const valSpan = yMax - yMin || 1;

    const mapX = (ms: number, index: number, total: number): number => {
      if (timeSpan <= 0) {
        if (total <= 1) {
          return PADDING.left + innerWidth / 2;
        }
        return PADDING.left + (index / (total - 1)) * innerWidth;
      }
      return PADDING.left + ((ms - minTime) / timeSpan) * innerWidth;
    };

    const mapY = (val: number): number => {
      return PADDING.top + innerHeight - ((val - yMin) / valSpan) * innerHeight;
    };

    const seriesGeometries: ChartSeriesGeometry[] = data.series.map((series, sIdx) => {
      const color = SERIES_COLORS[sIdx % SERIES_COLORS.length] ?? "#818cf8";
      const segments: PlottedPoint[][] = [];
      let currentSegment: PlottedPoint[] = [];
      let validCount = 0;
      let latestValue: number | null = null;

      series.points.forEach((pt, pIdx) => {
        const ms = Date.parse(pt.timestamp);
        if (!Number.isFinite(ms) || !isFiniteNumber(pt.value)) {
          if (currentSegment.length > 0) {
            segments.push(currentSegment);
            currentSegment = [];
          }
          return;
        }
        validCount += 1;
        latestValue = pt.value;
        currentSegment.push({
          x: mapX(ms, pIdx, series.points.length),
          y: mapY(pt.value),
          timestamp: pt.timestamp,
          value: pt.value,
        });
      });

      if (currentSegment.length > 0) {
        segments.push(currentSegment);
      }

      return {
        label: series.label,
        color,
        segments,
        validCount,
        latestValue,
      };
    });

    const yTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => {
      const tickValue = yMin + ratio * (yMax - yMin);
      return {
        value: tickValue,
        y: mapY(tickValue),
      };
    });

    const xTicks =
      timeSpan > 0
        ? [
            { x: PADDING.left, label: formatTimestamp(new Date(minTime).toISOString()) },
            {
              x: PADDING.left + innerWidth / 2,
              label: formatTimestamp(new Date(minTime + timeSpan / 2).toISOString()),
            },
            {
              x: PADDING.left + innerWidth,
              label: formatTimestamp(new Date(maxTime).toISOString()),
            },
          ]
        : [
            {
              x: PADDING.left + innerWidth / 2,
              label: formatTimestamp(new Date(minTime).toISOString()),
            },
          ];

    return {
      seriesGeometries,
      yTicks,
      xTicks,
      totalValidPoints: numericValues.length,
    };
  }, [data]);

  const tableRows = useMemo(() => {
    if (!data || !data.available || data.series.length === 0) {
      return [];
    }
    const timestampSet = new Set<string>();
    const bySeries = data.series.map((s) => {
      const map = new Map<string, number | null>();
      for (const pt of s.points) {
        timestampSet.add(pt.timestamp);
        map.set(pt.timestamp, isFiniteNumber(pt.value) ? pt.value : null);
      }
      return map;
    });

    const orderedTimestamps = Array.from(timestampSet).sort((a, b) => Date.parse(b) - Date.parse(a));
    return orderedTimestamps.map((timestamp) => ({
      timestamp,
      values: bySeries.map((map) => (map.has(timestamp) ? (map.get(timestamp) ?? null) : null)),
    }));
  }, [data]);

  return (
    <Card className="space-y-5 p-5 sm:p-6">
      <div className="flex flex-col gap-4 border-b border-slate-800 pb-4 lg:flex-row lg:items-end lg:justify-between">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-base font-semibold text-slate-100">Time-Series Telemetry</h2>
            {data && (
              <Badge variant={data.available ? "accent" : "warning"}>
                {data.available ? `Step ${data.step_seconds}s · ${data.unit}` : "Unavailable"}
              </Badge>
            )}
          </div>
          <p className="text-xs text-slate-400">
            {selectedSpec?.description ?? "Select an allowlisted Prometheus metric series."}
          </p>
        </div>

        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <label
              htmlFor="timeseries-metric-select"
              className="block text-xs font-medium text-slate-300"
            >
              Metric
            </label>
            <select
              id="timeseries-metric-select"
              value={selectedMetric}
              onChange={(event) => onMetricChange(event.target.value as TimeseriesMetricKey)}
              className="min-h-9 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-100 focus:border-indigo-500"
            >
              {TIMESERIES_METRICS.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.label} ({item.unit})
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label
              htmlFor="timeseries-window-select"
              className="block text-xs font-medium text-slate-300"
            >
              Time window
            </label>
            <select
              id="timeseries-window-select"
              value={selectedWindow}
              onChange={(event) => onWindowChange(event.target.value as TimeseriesWindow)}
              className="min-h-9 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-100 focus:border-indigo-500"
            >
              {TIMESERIES_WINDOWS.map((win) => (
                <option key={win} value={win}>
                  {win}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {error && (
        <ErrorAlert
          title={error.title}
          message={error.message}
          code={error.code}
          requestId={error.requestId}
        />
      )}

      {loading && !data ? (
        <div className="space-y-3">
          <Skeleton className="h-64 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : !data ? null : !data.available ? (
        <EmptyState
          icon={<LineChart className="h-5 w-5" aria-hidden="true" />}
          title="Time-series data is currently unavailable"
          description={
            data.unavailable_reason ??
            `Prometheus range telemetry is unavailable for ${data.metric_name}.`
          }
        />
      ) : chartModel === null ? (
        <EmptyState
          icon={<LineChart className="h-5 w-5" aria-hidden="true" />}
          title="No time-series points recorded"
          description={`Prometheus returned no non-empty samples for ${data.metric_name} over the ${data.window} window.`}
        />
      ) : (
        <div className="space-y-4">
          <figure className="space-y-3 rounded-md border border-slate-800 bg-slate-950/60 p-3.5 sm:p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
              <span className="font-mono text-slate-300">{data.metric_name}</span>
              <span>
                {loading ? "Updating…" : `${chartModel.totalValidPoints} samples`}
              </span>
            </div>

            <div className="w-full overflow-x-auto">
              <svg
                role="img"
                aria-label={`${selectedSpec?.label ?? data.metric} time-series chart over ${data.window} in ${data.unit}`}
                viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
                className="h-60 w-full min-w-[460px] select-none"
              >
                <title>
                  {selectedSpec?.label ?? data.metric} ({data.unit}) over {data.window}
                </title>

                {chartModel.yTicks.map((tick, idx) => (
                  <g key={idx}>
                    <line
                      x1={PADDING.left}
                      y1={tick.y}
                      x2={CHART_WIDTH - PADDING.right}
                      y2={tick.y}
                      stroke="#1e293b"
                      strokeDasharray="3 3"
                    />
                    <text
                      x={PADDING.left - 8}
                      y={tick.y + 4}
                      textAnchor="end"
                      fill="#94a3b8"
                      fontSize="11"
                      fontFamily="monospace"
                    >
                      {formatMetricValueWithUnit(tick.value, data.unit, "—")}
                    </text>
                  </g>
                ))}

                {chartModel.xTicks.map((tick, idx) => (
                  <text
                    key={idx}
                    x={tick.x}
                    y={CHART_HEIGHT - 10}
                    textAnchor={idx === 0 ? "start" : idx === chartModel.xTicks.length - 1 ? "end" : "middle"}
                    fill="#94a3b8"
                    fontSize="11"
                    fontFamily="monospace"
                  >
                    {tick.label}
                  </text>
                ))}

                {chartModel.seriesGeometries.map((series) => (
                  <g key={series.label}>
                    {series.segments.map((segment, segIdx) => (
                      <g key={segIdx}>
                        {segment.length > 1 && (
                          <path
                            d={buildStepPath(segment)}
                            fill="none"
                            stroke={series.color}
                            strokeWidth="2.25"
                            strokeLinejoin="round"
                            strokeLinecap="round"
                          />
                        )}
                        {(segment.length === 1 || segment.length <= 60) &&
                          segment.map((pt, ptIdx) => (
                            <circle
                              key={ptIdx}
                              cx={pt.x}
                              cy={pt.y}
                              r={segment.length === 1 ? 4 : 2.75}
                              fill={series.color}
                            >
                              <title>
                                {`${series.label} @ ${formatTimestampWithDate(pt.timestamp)}: ${formatMetricValueWithUnit(pt.value, data.unit)}`}
                              </title>
                            </circle>
                          ))}
                      </g>
                    ))}
                  </g>
                ))}
              </svg>
            </div>

            <figcaption className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/80 pt-3">
              <ul className="flex flex-wrap items-center gap-3 text-xs">
                {chartModel.seriesGeometries.map((series) => (
                  <li
                    key={series.label}
                    className="flex items-center gap-2 rounded border border-slate-800 bg-slate-900/80 px-2.5 py-1"
                  >
                    <span
                      aria-hidden="true"
                      className="h-2.5 w-2.5 rounded-full"
                      style={{ backgroundColor: series.color }}
                    />
                    <span className="font-mono text-slate-200">{series.label}</span>
                    <span className="font-mono text-slate-400">
                      Latest: {formatMetricValueWithUnit(series.latestValue, data.unit)}
                    </span>
                  </li>
                ))}
              </ul>

              <Button
                variant="ghost"
                onClick={() => setShowTable((prev) => !prev)}
                aria-expanded={showTable}
                className="border border-slate-800 text-xs"
              >
                <Table2 className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{showTable ? "Hide data table" : "Show data table"}</span>
              </Button>
            </figcaption>
          </figure>

          {showTable && tableRows.length > 0 && (
            <div
              tabIndex={0}
              role="region"
              aria-labelledby="timeseries-table-caption"
              className="max-h-64 overflow-auto rounded-md border border-slate-800"
            >
              <table className="w-full min-w-[480px] border-collapse text-left text-xs">
                <caption id="timeseries-table-caption" className="sr-only">
                  Time-series data samples for {selectedSpec?.label ?? data.metric} in {data.unit}
                </caption>
                <thead className="sticky top-0 bg-slate-950 uppercase tracking-wider text-slate-400">
                  <tr>
                    <th scope="col" className="border-b border-slate-800 px-3 py-2">
                      Timestamp
                    </th>
                    {data.series.map((s) => (
                      <th key={s.label} scope="col" className="border-b border-slate-800 px-3 py-2">
                        {s.label} ({data.unit})
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80 font-mono">
                  {tableRows.map((row) => (
                    <tr key={row.timestamp} className="hover:bg-slate-800/30">
                      <th scope="row" className="px-3 py-2 font-normal text-slate-300">
                        {formatTimestampWithDate(row.timestamp)}
                      </th>
                      {row.values.map((val, idx) => (
                        <td
                          key={data.series[idx]?.label ?? idx}
                          className={val === null ? "px-3 py-2 text-slate-500" : "px-3 py-2 text-slate-100"}
                        >
                          {formatMetricValueWithUnit(val, data.unit, "Unavailable")}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
