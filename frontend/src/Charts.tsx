import { useState } from "react";
import {
  Area,
  Bar,
  CartesianGrid,
  ComposedChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { money, percent, qty, type Metrics, colors } from "./api";
export default function Charts({ m, days }: { m: Metrics; days: number }) {
  const [plot, change] = useState("Spend");
  const moneyChart = plot === "Spend";
  const data = m.series.map((d) => ({
    ...d,
    spend: Number(d.spend),
    label: new Date(d.t).toLocaleString(
      "en-US",
      days === 1
        ? { hour: "numeric", timeZone: "UTC" }
        : { month: "short", day: "numeric", timeZone: "UTC" },
    ),
  }));
  const total = data.reduce((a, d) => a + d.tokens, 0);
  return (
    <div className="charts">
      <article className="box chart">
        <header>
          <h2>Usage over time</h2>
          <div className="seg">
            {["Spend", "Tokens"].map((x) => (
              <button
                key={x}
                className={plot === x ? "chosen" : ""}
                onClick={() => change(x)}
              >
                {x}
              </button>
            ))}
          </div>
        </header>
        <div className="legend">
          <i
            className="dot"
            style={{ background: moneyChart ? colors[0] : colors[1] }}
          />
          {moneyChart ? "Spend (USD)" : qty(total) + " tokens"} ·{" "}
          {days === 1 ? "Hourly" : "Daily"} · UTC
        </div>
        <div className="plot">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart
              data={data}
              margin={{ top: 10, right: 12, left: 0, bottom: 2 }}
            >
              <defs>
                <linearGradient id="fill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={colors[0]} stopOpacity={0.38} />
                  <stop
                    offset="100%"
                    stopColor={colors[0]}
                    stopOpacity={0.01}
                  />
                </linearGradient>
              </defs>
              <CartesianGrid
                vertical={false}
                stroke="#2b2e38"
                strokeDasharray="4 4"
              />
              <XAxis
                dataKey="label"
                tickMargin={12}
                minTickGap={20}
                axisLine={false}
                tickLine={false}
              />
              <YAxis
                width={52}
                tickMargin={10}
                axisLine={false}
                tickLine={false}
                tickFormatter={(x) =>
                  moneyChart
                    ? "$" + x
                    : Intl.NumberFormat("en", { notation: "compact" }).format(x)
                }
              />
              <Tooltip
                contentStyle={{
                  background: "#20222b",
                  border: "1px solid #393c4b",
                  borderRadius: 8,
                }}
                cursor={{ stroke: "#747489", fill: "#242631" }}
                formatter={(v) =>
                  moneyChart ? money(Number(v), 4) : qty(Number(v))
                }
              />
              {moneyChart ? (
                <Area
                  type="monotone"
                  name="Spend"
                  dataKey="spend"
                  stroke={colors[0]}
                  strokeWidth={2.5}
                  fill="url(#fill)"
                  activeDot={{ r: 4 }}
                  isAnimationActive={false}
                />
              ) : (
                <Bar
                  name="Tokens"
                  dataKey="tokens"
                  fill={colors[1]}
                  radius={[4, 4, 0, 0]}
                  maxBarSize={36}
                  isAnimationActive={false}
                />
              )}
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </article>
      <article className="box breakdown">
        <h2>Spend by model</h2>
        <div className="stack">
          {m.models.map((row, i) => (
            <span
              key={row.model}
              style={{
                width: (m.spend ? (100 * row.spend) / m.spend : 0) + "%",
                background: colors[i % 5],
              }}
            />
          ))}
        </div>
        {!m.models.length && <p>No usage in this period.</p>}
        {m.models.map((row, i) => (
          <div key={row.model} className="modelRow">
            <i style={{ background: colors[i % 5] }} />
            {row.model}
            <b>{money(row.spend)}</b>
            <small>{percent(row.spend, m.spend)}%</small>
          </div>
        ))}
      </article>
    </div>
  );
}
