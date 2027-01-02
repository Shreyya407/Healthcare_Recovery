import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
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
        <span className="mono" style={{ color: "#f1f5f9", fontWeight: 500 }}>
          {item.displayValue}
        </span>
      </div>
      {item.note && (
        <div className="small muted" style={{ marginTop: 4 }}>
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
          margin={{ top: 8, right: 64, left: 4, bottom: 6 }}
        >
          <CartesianGrid horizontal={false} stroke="#233041" strokeDasharray="3 3" />
          <XAxis
            type="number"
            domain={domain ?? [0, "auto"]}
            tick={{ fill: "#8b99ab", fontSize: 11.5, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={{ stroke: "#314054" }}
            tickLine={{ stroke: "#314054" }}
            unit={unit}
          />
          <YAxis
            type="category"
            dataKey="label"
            width={138}
            tick={{ fill: "#c5d0dc", fontSize: 12 }}
            axisLine={{ stroke: "#314054" }}
            tickLine={false}
          />
          <Tooltip
            cursor={{ fill: "rgba(59, 130, 246, 0.08)" }}
            content={<CustomTooltip valueLabel={valueLabel} />}
          />
          <Bar dataKey="value" radius={[0, 3, 3, 0]} barSize={20}>
            {data.map((entry) => (
              <Cell
                key={entry.key}
                fill={entry.isProposed ? proposedColor : baselineColor}
              />
            ))}
            <LabelList
              dataKey="displayValue"
              position="right"
              style={{
                fill: "#d7e0ea",
                fontSize: 11.5,
                fontFamily: "JetBrains Mono, monospace",
              }}
            />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
