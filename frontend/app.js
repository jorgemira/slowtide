import htmx from "htmx.org";
import Alpine from "@alpinejs/csp";

htmx.config.includeIndicatorStyles = false; // blocked by our CSP, and unused
htmx.config.allowEval = false;
htmx.config.historyCacheSize = 0; // keep health data out of localStorage
window.htmx = htmx;

// ── Offline queue ───────────────────────────────────────────────────────────
const KEY = "slowtide-queue";
const me = () => document.body.dataset.user || "";
function load() {
  try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch { return []; }
}
function store(items) {
  try { localStorage.setItem(KEY, JSON.stringify(items)); return true; } catch { return false; }
}
function say(text, error = false) {
  document.querySelector(".toast")?.remove();
  const box = document.createElement("div");
  box.className = "toast" + (error ? " err" : "");
  box.setAttribute("role", "status");
  const label = document.createElement("span");
  label.textContent = text;
  box.append(label);
  document.body.append(box);
  setTimeout(() => box.remove(), error ? 9000 : 4500);
}
const uuid = () => crypto.randomUUID?.() ??
  "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) =>
    (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16));

let busy = false;
async function replay() {
  if (busy || !me() || !load().length || !navigator.onLine) return;
  busy = true;
  let saved = 0;
  try {
    const session = await fetch("/session/");
    if (!session.ok || session.redirected) return; // signed out or server trouble: keep everything
    const { csrf, user } = await session.json();
    for (const item of load().filter((i) => i.user === String(user) && !i.failed)) {
      const body = new URLSearchParams(item.body);
      const answer = await fetch(item.url, { method: "POST", body, headers: { "X-CSRFToken": csrf }, redirect: "manual" });
      if (answer.type === "opaqueredirect" || answer.ok) {
        store(load().filter((i) => i.id !== item.id));
        saved++;
      } else if (answer.status === 422 || answer.status === 404) {
        const why = answer.status === 422 ? await answer.text() : "not found";
        store(load().map((i) => (i.id === item.id ? { ...i, failed: why } : i)));
        say(`An offline entry could not be saved: ${why}`, true);
      } else break; // 403/5xx: try again later, in order
    }
  } catch { /* still offline */ } finally { busy = false; badge(); }
  if (saved) {
    say(`${saved} offline ${saved === 1 ? "entry" : "entries"} saved`);
    if (document.querySelector("#day") && !document.activeElement?.matches("input,textarea")) setTimeout(() => location.reload(), 900);
  }
}
function badge() {
  const el = document.querySelector("#pending");
  if (!el) return;
  const mine = load().filter((i) => i.user === me());
  el.hidden = !mine.length;
  const failed = mine.filter((i) => i.failed).length;
  el.textContent = failed ? `${mine.length} unsaved, ${failed} rejected` : `${mine.length} waiting to sync`;
}

// Every submission gets its own id, so a retry is applied once but a second tap is a new entry.
document.addEventListener("htmx:configRequest", (e) => {
  const token = (document.cookie.match(/(?:^|; )__Host-csrftoken=([^;]+)/)
    ?? document.cookie.match(/(?:^|; )csrftoken=([^;]+)/))?.[1];
  if (token) e.detail.headers["X-CSRFToken"] = token;
  if (e.detail.elt.closest?.("[data-log]")) e.detail.parameters.set
    ? e.detail.parameters.set("op_id", uuid()) : (e.detail.parameters.op_id = uuid());
});
document.addEventListener("htmx:sendError", (e) => {
  if (!e.detail.elt.closest?.("[data-log]")) return say("No connection", true);
  const config = e.detail.requestConfig;
  const data = new URLSearchParams();
  for (const [k, v] of config.formData ?? Object.entries(config.parameters)) if (k !== "csrfmiddlewaretoken") data.append(k, v);
  const item = { id: data.get("op_id"), user: me(), url: config.path, body: data.toString() };
  if (!store([...load(), item])) return say("Could not save offline", true);
  const button = e.detail.requestConfig.triggeringEvent?.submitter;
  if (button?.closest(".seg")) {
    button.closest(".seg").querySelectorAll(".btn").forEach((b) => b.classList.remove("on"));
    button.classList.add("on");
  }
  badge();
  say("Saved on this phone. It will sync when you're back online.");
});
document.addEventListener("htmx:responseError", (e) => {
  if (e.detail.xhr.status !== 401) say("Something went wrong. Nothing was changed.", true);
});
// A fold the user opened or closed by hand stays that way while they work on the day.
let chosen = {};
document.addEventListener("click", (e) => {
  const fold = e.target.closest?.("summary")?.parentElement;
  if (fold?.dataset.sec) chosen[fold.dataset.sec] = !fold.open;
});
document.addEventListener("htmx:afterSwap", () => {
  for (const fold of document.querySelectorAll("#day [data-sec]")) if (fold.dataset.sec in chosen) fold.open = chosen[fold.dataset.sec];
  document.querySelector("#day")?.classList.add("swapped");
  fadeToast();
});
function fadeToast() {
  const box = document.querySelector(".toast");
  if (box) setTimeout(() => box.remove(), box.classList.contains("err") ? 9000 : 7000);
}
window.addEventListener("online", replay);
document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && replay());

// ── Small behaviours ────────────────────────────────────────────────────────
Alpine.data("picker", () => ({
  count: 0,
  get none() { return this.count === 0; },
  get label() { return this.count ? `${this.count} selected` : "Tap days to select"; },
  update() { this.count = this.$root.querySelectorAll("input[name=days]:checked").length; },
}));
let touch = null;
document.addEventListener("touchstart", (e) => {
  const t = e.touches[0];
  touch = e.target.closest("[data-swipe]") ? [t.clientX, t.clientY] : null;
}, { passive: true });
document.addEventListener("touchend", (e) => {
  if (!touch) return;
  const dx = e.changedTouches[0].clientX - touch[0], dy = e.changedTouches[0].clientY - touch[1];
  if (Math.abs(dx) > 60 && Math.abs(dy) < 40) document.querySelector(dx > 0 ? "#prev" : "#next")?.click();
  touch = null;
}, { passive: true });
document.addEventListener("submit", async (e) => {
  if (!e.target.matches("[data-logout]")) return;
  // Leaving the account removes cached pages from this phone; unsynced entries stay for its owner.
  for (const name of await caches?.keys?.() ?? []) await caches.delete(name);
});

// ── Tour ────────────────────────────────────────────────────────────────────
// Swiping works by itself (scroll snapping); this adds the buttons, the counter and arrow keys.
function tour() {
  const box = document.querySelector("[data-tour]");
  if (!box) return;
  const slides = [...box.children], count = document.querySelector("[data-count]");
  const [back, next] = document.querySelectorAll("[data-step]");
  const smooth = matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
  const current = () => Math.round(box.scrollLeft / (box.clientWidth + 16));
  const go = (i) => box.scrollTo({ left: Math.max(0, Math.min(slides.length - 1, i)) * (box.clientWidth + 16), behavior: smooth });
  const show = () => {
    const i = current();
    count.textContent = `${i + 1} of ${slides.length}`;
    back.disabled = i === 0;
    next.hidden = i === slides.length - 1;
    if (history.replaceState) history.replaceState(null, "", `#${slides[i].id}`);
  };
  back.addEventListener("click", () => go(current() - 1));
  next.addEventListener("click", () => go(current() + 1));
  box.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); go(current() + (e.key === "ArrowRight" ? 1 : -1)); }
  });
  let wait = 0;
  box.addEventListener("scroll", () => { clearTimeout(wait); wait = setTimeout(show, 80); }, { passive: true });
  const start = slides.findIndex((s) => `#${s.id}` === location.hash);
  if (start > 0) box.scrollLeft = start * (box.clientWidth + 16);
  show();
}

// ── Copy ────────────────────────────────────────────────────────────────────
// A button with data-copy="id" copies that element's text. Without clipboard access it selects the text instead.
document.addEventListener("click", async (e) => {
  const button = e.target.closest("[data-copy]");
  const source = button && document.getElementById(button.dataset.copy);
  if (!source) return;
  try {
    await navigator.clipboard.writeText(source.textContent);
    button.textContent = "Copied";
  } catch {
    getSelection().selectAllChildren(source);
    button.textContent = "Selected, copy it from the menu";
  }
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
document.addEventListener("DOMContentLoaded", () => {
  Alpine.start();
  tour();
  badge();
  fadeToast();
  replay();
});
