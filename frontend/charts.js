import * as echarts from "echarts/core";
import { BarChart, LineChart, ScatterChart } from "echarts/charts";
import { GridComponent, MarkLineComponent, TooltipComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
echarts.use([BarChart, LineChart, ScatterChart, GridComponent, MarkLineComponent, TooltipComponent, SVGRenderer]);

const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const line = document.querySelector("#weight-chart"), bars = document.querySelector("#week-chart");
const A = echarts.init(line, null, { renderer: "svg" }), B = echarts.init(bars, null, { renderer: "svg" });
const form = document.querySelector("#range");
const short = (t) => new Date(t).toLocaleDateString("en-GB", { day: "numeric", month: "short" });

function tip(title, rows) {
  const box = document.createElement("div");
  const head = document.createElement("div");
  head.textContent = title;
  box.append(head);
  for (const [name, value, color] of rows) {
    const row = document.createElement("div"), key = document.createElement("span"), strong = document.createElement("b");
    Object.assign(key.style, { display: "inline-block", width: "12px", height: "3px", background: color, marginRight: "7px", verticalAlign: "middle" });
    strong.textContent = value;
    row.append(key, strong, document.createTextNode(` ${name}`));
    box.append(row);
  }
  return box;
}
function base() {
  return {
    animationDuration: 500, grid: { left: 38, right: 12, top: 12, bottom: 28 },
    textStyle: { fontFamily: "Outfit, sans-serif" },
    tooltip: { trigger: "axis", confine: true, backgroundColor: css("--raise"), borderWidth: 0, textStyle: { color: css("--ink"), fontSize: 13 } },
  };
}
const axis = () => ({ axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: css("--soft"), hideOverlap: true }, splitLine: { lineStyle: { color: css("--line") } } });

let data;
function draw() {
  if (!data) return;
  const [s1, s2, s3, soft] = ["--s1", "--s2", "--s3", "--soft"].map(css);
  const series = [
    { name: "Weigh-in", type: "scatter", data: data.weights, symbolSize: 6, itemStyle: { color: soft, opacity: 0.6 } },
    { name: "Plan", type: "line", data: data.path, showSymbol: false, lineStyle: { width: 2, color: s2 }, itemStyle: { color: s2 } },
    { name: "Trend", type: "line", data: data.trend, showSymbol: false, lineStyle: { width: 2, color: s3 }, itemStyle: { color: s3 } },
  ];
  series[2].markLine = {
    symbol: "none", silent: true, lineStyle: { color: soft, width: 1, type: "dashed" },
    data: data.markers.map(([d, label]) => ({ xAxis: d, label: { formatter: () => label, color: css("--ink"), position: "insideEndTop", fontSize: 12 } })),
  };
  if (data.ahead.length) {
    const band = { type: "line", stack: "band", showSymbol: false, lineStyle: { opacity: 0 }, silent: true, tooltip: { show: false } };
    series.push({ ...band, name: "_low", data: data.ahead.map(([d, , low]) => [d, low]) },
      { ...band, name: "_band", data: data.ahead.map(([d, , low, high]) => [d, +(high - low).toFixed(1)]), areaStyle: { color: s1, opacity: 0.16 } },
      { name: "Expected", type: "line", data: data.ahead.map(([d, mid]) => [d, mid]), showSymbol: false, lineStyle: { width: 2, color: s1 }, itemStyle: { color: s1 } });
  }
  const x = axis();
  A.setOption({
    ...base(), xAxis: { type: "time", ...x, splitLine: { show: false }, axisLabel: { ...x.axisLabel, formatter: short } },
    yAxis: { type: "value", scale: true, minInterval: 1, ...axis() },
    series,
    tooltip: { ...base().tooltip, axisPointer: { type: "line", lineStyle: { color: soft } },
      formatter: (ps) => tip(short(ps[0].axisValue), ps.filter((p) => !p.seriesName.startsWith("_")).map((p) => [p.seriesName, `${p.value[1].toFixed(1)} kg`, p.color])) },
  }, true);
  const names = [["Rowing", s1], ["Gym", s2], ["Other", s3]];
  B.setOption({
    ...base(), xAxis: { type: "category", data: data.weeks.map(([d]) => short(d)), ...axis() }, yAxis: { type: "value", ...axis() },
    series: names.map(([name, color], i) => ({ name, type: "bar", stack: "m", barMaxWidth: 18, data: data.weeks.map((w) => w[i + 1]),
      itemStyle: { color, borderColor: css("--card"), borderWidth: 1, borderRadius: 3 } })),
    tooltip: { ...base().tooltip, axisPointer: { type: "none" }, formatter: (ps) => tip(`Week of ${ps[0].axisValue}`, ps.map((p) => [p.seriesName, `${p.value} min`, p.color])) },
  }, true);
}
async function refresh() {
  line.style.opacity = 0.5;
  try {
    const response = await fetch(`/trends/data/?${new URLSearchParams(new FormData(form))}`);
    if (response.ok) data = await response.json();
    draw();
  } catch { /* offline: the table below still works */ } finally { line.style.opacity = 1; }
}
// A thumb is wider than a dot, so a tap anywhere picks the weigh-in nearest in time.
let shown = null;
A.getZr().on("click", (e) => {
  if (!data?.weights.length || !A.containPixel("grid", [e.offsetX, e.offsetY])) return;
  const at = A.convertFromPixel({ xAxisIndex: 0 }, e.offsetX);
  const gap = ([d]) => Math.abs(new Date(d) - at);
  const near = data.weights.reduce((a, b) => (gap(b) < gap(a) ? b : a))[0];
  const edge = A.convertToPixel({ xAxisIndex: 0 }, near);
  if (near === shown || Math.abs(edge - e.offsetX) > 30) return;
  shown = near;
  window.htmx.ajax("GET", `/trends/weigh-in/${near}/`, { target: "#explain", swap: "innerHTML" }).catch(() => { shown = null; });
});
form.addEventListener("change", refresh);
form.addEventListener("submit", (e) => e.preventDefault());
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);
new ResizeObserver(() => { A.resize(); B.resize(); }).observe(line);
refresh();
