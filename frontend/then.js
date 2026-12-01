import * as echarts from "echarts/core";
import { LineChart, ScatterChart } from "echarts/charts";
import { GridComponent, MarkLineComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
echarts.use([LineChart, ScatterChart, GridComponent, MarkLineComponent, SVGRenderer]);

const DAY = 864e5;
const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const [box, slide, play, title, rows] = ["#then-chart", "#when", "#play", "#then-day", "#then-rows"].map((q) => document.querySelector(q));
const chart = echarts.init(box, null, { renderer: "svg" });
// Dates are handled as UTC midnights, so a clock change never shifts a day.
const ms = (d) => Date.parse(`${d}T00:00:00Z`);
const say = (t, year) => new Date(t).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC", ...(year && { year: "numeric" }) });

let data, low, high, timer = 0, frame = 0;
function outcome(t) {
  const last = data.trend.at(-1)[0];
  if (t > last) return null;
  for (let off = 0; off <= data.near; off++) for (const at of [t - off * DAY, t + off * DAY]) if (data.real.has(at)) return data.real.get(at);
  return undefined;
}
function draw() {
  frame = 0;
  if (!data) return;
  const [day, , ahead] = data.snapshots[+slide.value];
  const [s1, s3, soft, line, ink] = ["--s1", "--s3", "--soft", "--line", "--ink"].map(css);
  title.textContent = say(day, true);
  slide.setAttribute("aria-valuetext", say(day, true));
  const from = day - 60 * DAY, to = day + (ahead.length - 1) * data.step * DAY;
  const inside = ([t]) => t >= from && t <= to;
  const at = (i) => day + i * data.step * DAY;
  const label = { color: soft, hideOverlap: true };
  const band = { type: "line", stack: "band", showSymbol: false, lineStyle: { opacity: 0 }, silent: true };
  chart.setOption({
    animation: false, useUTC: true, textStyle: { fontFamily: "Outfit, sans-serif" }, grid: { left: 38, right: 12, top: 12, bottom: 28 },
    xAxis: { type: "time", min: from, max: to, axisLine: { show: false }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { ...label, formatter: (t) => say(t) } },
    yAxis: { type: "value", min: low, max: high, axisLabel: { ...label, showMinLabel: false, showMaxLabel: false }, splitLine: { lineStyle: { color: line } } },
    series: [
      { ...band, data: ahead.map(([, l], i) => [at(i), l]) },
      { ...band, data: ahead.map(([, l, h], i) => [at(i), +(h - l).toFixed(1)]), areaStyle: { color: s1, opacity: 0.16 } },
      { type: "scatter", silent: true, data: data.weights.filter(inside).map(([t, v]) => ({ value: [t, v], itemStyle: { opacity: t <= day ? 0.6 : 0.2 } })), symbolSize: 5, itemStyle: { color: soft } },
      { type: "line", silent: true, data: data.line.filter(inside), showSymbol: false, connectNulls: false, lineStyle: { width: 2, color: s3 } },
      { type: "line", silent: true, data: ahead.map(([m], i) => [at(i), m]), showSymbol: false, lineStyle: { width: 2, color: s1 },
        markLine: { symbol: "none", silent: true, label: { show: false }, lineStyle: { color: ink, width: 1, type: "dashed" }, data: [{ xAxis: day }] } },
    ],
  }, true);
  rows.replaceChildren(...data.horizons.map((weeks) => {
    const [mid, l, h] = ahead[(weeks * 7) / data.step], real = outcome(day + weeks * 7 * DAY);
    const tr = document.createElement("tr");
    const r = real == null ? null : +real.toFixed(1);
    const how = real === null ? "Not yet" : real === undefined ? "No weigh-ins" : `${r.toFixed(1)}${r < l ? ", below" : r > h ? ", above" : ", in range"}`;
    for (const text of [`${weeks} week${weeks > 1 ? "s" : ""}`, mid.toFixed(1), `${l.toFixed(1)} to ${h.toFixed(1)}`, how]) {
      const td = document.createElement("td");
      td.textContent = text;
      tr.append(td);
    }
    return tr;
  }));
}
const later = () => { frame ||= requestAnimationFrame(draw); };
function stop() {
  clearInterval(timer);
  timer = 0;
  play.textContent = "Play";
}
play.addEventListener("click", () => {
  if (timer) return stop();
  if (!data) return;
  if (+slide.value >= +slide.max) slide.value = 0;
  play.textContent = "Stop";
  timer = setInterval(() => {
    slide.value = +slide.value + 1;
    later();
    if (+slide.value >= +slide.max) stop();
  }, 60);
});
slide.addEventListener("input", () => { if (timer) stop(); later(); });
document.addEventListener("visibilitychange", () => document.hidden && timer && stop());
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", later);
new ResizeObserver(() => chart.resize()).observe(box);
fetch("/trends/then/data/").then(async (answer) => {
  if (!answer.ok || answer.redirected) throw new Error();
  const got = await answer.json(), time = ([d, ...rest]) => [ms(d), ...rest];
  for (const key of ["weights", "trend", "snapshots"]) got[key] = got[key].map(time);
  got.real = new Map(got.trend);
  // Break the line across long gaps instead of drawing weight nobody measured.
  got.line = got.trend.flatMap(([t, v], i) => (i && t - got.trend[i - 1][0] > 21 * DAY ? [[t - DAY, null], [t, v]] : [[t, v]]));
  const all = [...got.weights.map((w) => w[1]), ...got.snapshots.flatMap((s) => s[2].map((a) => a[1])), ...got.snapshots.flatMap((s) => s[2].map((a) => a[2]))];
  low = Math.floor(Math.min(...all)) - 1;
  high = Math.ceil(Math.max(...all)) + 1;
  slide.max = got.snapshots.length - 1;
  data = got;
  // Opens where there is already an outcome to look at.
  const start = got.snapshots.findLastIndex(([t]) => outcome(t + 28 * DAY) != null);
  slide.value = start < 0 ? slide.max : start;
  draw();
}).catch(() => { title.textContent = "No connection"; });
