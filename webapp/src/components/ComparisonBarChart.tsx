import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

export interface ComparisonDatum {
  key: string;
  label: string;
  value: number;
  displayValue: string;
  isProposed?: boolean;
  note?: string;
}

interface ComparisonBarChartProps {
  data: ComparisonDatum[];
  unit: string;
  domain?: [number, number];
  baselineColor?: string;
  proposedColor?: string;
  valueLabel: string;
}

interface TooltipPayloadItem {
  payload?: ComparisonDatum;
}

function CustomTooltip({
  active,
  payload,
  valueLabel,
}: {
  active?: boolean;
  payload?: TooltipPayloadItem[];
  valueLabel: string;
}) {
  if (!active || !payload?.length || !payload[0].payload) return null;
  const item = payload[0].payload;
  return (
    <div className="chart-tooltip">
      <div className="chart-tooltip-label">{item.label}</div>
      <div className="chart-tooltip-row">
        <span>{valueLabel}</span>
        <span className="mono" style={{ color: "#e6edf3" }}>
          {item.displayValue}
        </span>
      </div>
      {item.note && (
        <div className="tiny muted" style={{ marginTop: 3 }}>
          {item.note}
        </div>
      )}
    </div>
  );
}

export function ComparisonBarChart({
  data,
  unit,
  domain,
  baselineColor = "#475569",
  proposedColor = "#2dd4bf",
  valueLabel,
}: ComparisonBarChartProps) {
  return (
    <div className="chart-container">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart
          data={data}
          layout="vertical"
          margin={{ top: 6, right: 18, left: 6, bottom: 4 }}
        >
          <CartesianGrid horizontal={false} stroke="#1e2835" strokeDasharray="3 3" />
          <XAxis
            type="number"
            domain={domain ?? [0, "auto"]}
            tick={{ fill: "#6e7b8b", fontSize: 10.5, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={{ stroke: "#293545" }}
            tickLine={{ stroke: "#293545" }}
            unit={unit}
          />
          <YAxis
            type="category"
            dataKey="label"
            width={118}
            tick={{ fill: "#9ba8b7", fontSize: 11 }}
            axisLine={{ stroke: "#293545" }}
            tickLine={false}
          />
          <Tooltip
            cursor={{ fill: "rgba(59, 130, 246, 0.06)" }}
            content={<CustomTooltip valueLabel={valueLabel} />}
          />
          <Bar dataKey="value" radius={[0, 3, 3, 0]} barSize={18}>
            {data.map((entry) => (
              <Cell
                key={entry.key}
                fill={entry.isProposed ? proposedColor : baselineColor}
              />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
