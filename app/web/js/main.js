// Shell: banner, steps, saving, live updates.
import {T, WINDOW, lang, people, releases, loadData, status, post, token, fmt, topic, nameOf, h, icon, toast} from "./util.js";
import {createRoster} from "./roster.js";
import {createResult} from "./result.js";
import {createScan} from "./scan.js";

const root = document.getElementById("app");
export const app = {
  owned: new Set(), gear: new Set(), voidUnlocked: false, way: "custom", stages: new Map(), scanned: false,
  affection: 15, points: null,             // how far everybody was raised, and {each step: its points}; null: no calculator knows it
  check: new Set(), crops: new Map(),       // read by a scan and not confirmed yet; crops only live in this window
  view: {mode: "idle", crystal: "붕괴", length: 60, boss: "빙하", level: null, boss_levels: {}}, levels: null, cards: {}, paused: false, page: "roster",

  own(ids, on) {
    for (const id of ids) { on ? this.owned.add(id) : this.owned.delete(id); this.check.delete(id); }
    changed();
  },
  replace(ids, gear, way, values) {
    this.owned = new Set(ids);
    this.gear = new Set(gear);
    this.way = way;
    this.stages = new Map(values);
    this.check = new Set();
    changed();
  },
  // Breakthroughs. The typed values stay in both ways, also for characters that are not owned.
  stageOf(id) { return this.stages.get(id) ?? 0; },
  // A 0 that was read or typed is a value too. Without any, everybody counts as 명함 only because nobody said more.
  blank() { return this.way === "custom" && ![...this.owned].some(id => this.stages.has(id)); },
  scan() { this.go("roster", () => roster.scan()); },
  toLane(lane) { this.go("roster", () => roster.toLane(lane)); },
  toGear() { const near = this.page === "roster"; this.go("roster", () => roster.toGear(near)); },
  setWay(way) { this.way = way; changed(); },
  setAffection(n) { this.affection = n; changed(); },
  setStages(rows) {
    for (const [id, n] of rows) { this.owned.add(id); this.stages.set(id, n); this.check.delete(id); }
    changed();
  },
  touched() { changed(); },
  memory(ids, way) {                  // -> undo for these characters only; later clicks on others stay. way: of a scan
    const scanned = this.scanned;
    const old = ids.map(id => [id, this.owned.has(id), this.stages.get(id), this.check.has(id)]);
    return () => {
      for (const [id, own, n, ask] of old) {
        ask ? this.check.add(id) : this.check.delete(id);
        own ? this.owned.add(id) : this.owned.delete(id);
        n === undefined ? this.stages.delete(id) : this.stages.set(id, n);
      }
      if (way) { this.way = way; this.scanned = scanned; }
      changed();
    };
  },
  track(codes, on) { for (const code of codes) on ? this.gear.add(code) : this.gear.delete(code); changed(); },
  save: () => save(),
  unlockVoid(on) {
    this.voidUnlocked = on;
    if (!on && this.view.crystal === "허공") this.view = {...this.view, crystal: "붕괴"};
    changed();
    if (this.page !== "roster") this.plan();
  },
  look(part) {
    this.view = {...this.view, ...part};
    seen().update();
    // Without a plan of this roster there is nothing to look at yet.
    // In line with the saves: an older save must not arrive later and bring the old view back.
    const tab = this.page;
    if (tab !== "roster" && this.owned.size) saving = saving.then(async () => {
      const saved = await guarded(post("look", {view: this.view, tab}));
      if (saved?.rev === rev + 1) rev = saved.rev;      // our own save. A bigger step: another window saved too, and receive() reads it
    });
  },
  async plan() {
    const tab = this.page, request = ++planRequest;
    const current = () => request === planRequest && tab !== "roster" && this.page === tab && location.hash === "#" + tab;
    // Not saved: the server would calculate the roster before it. The save that works plans again.
    do {
      const saved = await save();
      if (!current()) return;
      if (!saved) { this.cards = {}; return seen().update(); }
    } while (dirty);
    if (!this.owned.size) { this.cards = {}; return seen().update(); }
    planned = signature();
    const state = await guarded(post("plan", {tab}));
    if (state && current()) receive(state);
  },
  stop() { ++planRequest; guarded(post("stop")); },
  retry(card) { guarded(post("retry", {card})); },
  go(page, then) {
    if (location.hash === "#" + page) { show(); return then?.(); }
    if (then) addEventListener("hashchange", then, {once: true});
    location.hash = page;
  }
};
const seen = () => app.page === "boss" ? bosses : result;
let roster, result, bosses, withBosses, scan, parts,        // bosses: made when its page is opened for the first time
  planned = "", planRequest = 0, rev = 0, timer, dirty = false, sending = 0, failed = false, saving = Promise.resolve(), over = false, leaving = false;
let received = 0, taken = {rev: 0, order: 0};       // the states of the server in the order they came, and the last one that was shown

async function guarded(promise) {
  try { return await promise; } catch (err) { if (!over && err.status) toast(T.notice.requestFailed); return null; }
}

function profile() {
  return {owned: [...app.owned], breakthrough_mode: app.way, breakthroughs: Object.fromEntries(app.stages), scanned: app.scanned,
    tracked_gear: [...app.gear], check: [...app.check], affection: app.affection, void_unlocked: app.voidUnlocked, view: app.view};
}
// Everything the calculation depends on. Cards of another signature are never shown. 허공 only decides which cards there are.
function signature() {
  const owned = [...app.owned].sort();
  return JSON.stringify([owned, [...app.gear].sort(), app.way, app.way === "custom" ? owned.map(id => app.stageOf(id)) : 0, app.affection]);
}
const allowed = cards => app.voidUnlocked ? cards : Object.fromEntries(Object.entries(cards).filter(([name]) => !name.includes("허공")));
function changed() {
  dirty = true;
  app.cards = signature() === planned ? allowed(app.cards) : {};
  clearTimeout(timer);
  timer = setTimeout(save, 250);
  update();
}
// -> whether everything up to now is saved. A save that failed is tried again by itself.
function save() {
  clearTimeout(timer);
  if (over) return Promise.resolve(false);
  if (dirty) {
    dirty = false;
    sending++;
    saving = saving.then(async () => {
      try {
        rev = (await post("profile", profile())).rev;
        sending--;
      } catch (err) {
        sending--;
        dirty = failed = true;
        if (err.status) parts.saveFailed.hidden = false;       // without an answer the program is gone: listen() tells
        clearTimeout(timer);
        timer = setTimeout(save, 3000);
        return;
      }
      parts.saveFailed.hidden = true;
      if (failed && app.page !== "roster") setTimeout(() => app.plan());
      failed = false;
    });
  }
  return saving.then(() => !failed);
}
// Also what waits behind another request: that one is not sent any more once the page is gone.
addEventListener("pagehide", () => { if (dirty || sending) { post("profile", profile(), true).catch(() => {}); dirty = false; } });

function adopt(p) {
  app.owned = new Set(p.owned);
  app.gear = new Set(p.tracked_gear);
  app.voidUnlocked = p.void_unlocked;
  app.way = p.breakthrough_mode;
  app.stages = new Map(Object.entries(p.breakthroughs).map(([id, n]) => [Number(id), n]));
  app.scanned = p.scanned;
  app.check = new Set(p.check);
  app.affection = p.affection;
  app.view = p.void_unlocked ? p.view : {...p.view, crystal: "붕괴"};
}
// Ended in the notification area, or in another window: what was just clicked is still saved.
async function ended() {
  if (leaving) return;
  leaving = true;
  await Promise.race([save(), new Promise(r => setTimeout(r, 500))]);
  finish(T.notice.closed);
}
function receive(state, order) {
  if (order === undefined) {
    order = ++received;
    if (state.ending) return ended();
    if ("update" in state) showUpdate(state.update);
    if ("scan" in state) scan.update(state.scan);
  }
  if (state.rev !== undefined && state.rev < rev) return;          // sent before the last save
  if (state.rev === undefined || state.rev === rev) {
    taken = {rev, order};
    if (signature() === planned) app.cards = allowed(state.cards);
    app.paused = state.paused;
    app.slow = state.slow;
    app.busy = state.busy;               // the name of the card that is calculated
    if (app.page !== "roster") seen().update();
  }
  // Another window changed the roster.
  if (state.rev !== undefined && state.rev > rev && !dirty) {
    saving = saving.then(async () => {
      if (dirty || sending || state.rev < rev) return;
      if (state.rev === rev) {
        if (taken.rev < rev || order > taken.order) receive(state, order);       // the save caught up, and no later state of it was taken
        return;
      }
      const at = app.view, boot = await guarded(post("boot"));
      if (boot && !dirty && !sending && boot.rev > rev) {
        const now = () => signature() + app.voidUnlocked, before = now();
        rev = boot.rev;
        adopt(app.view === at ? boot.profile : {...boot.profile, view: app.view});       // clicked in the meantime
        if (now() !== before) {
          app.cards = {};
          if (app.page !== "roster") app.plan();
        } else receive(boot.state, order);       // as old as this state: what came while we waited is newer
        update();
      }
    });
  }
}

async function listen() {
  let failures = 0;
  while (!over) {
    try {
      const res = await fetch("/api/events", {headers: {"X-Note-Token": token, "X-Note-Window": WINDOW}, cache: "no-store"});
      if (res.status === 403) return location.reload();
      if (!res.ok) throw Error(res.status);
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let text = "";
      for (;;) {
        const {value, done} = await reader.read();
        if (done) break;
        failures = 0;
        text += value;
        const lines = text.split("\n");
        text = lines.pop();
        const last = lines.filter(Boolean).at(-1);
        if (last) receive(JSON.parse(last));
      }
    } catch { /* counted below */ }
    if (over) return;
    const renewing = app.update?.phase === "ready";     // the new version answers at the same address, with another token
    if (++failures > (renewing ? 90 : 4)) return finish(renewing ? T.update.reopen : T.notice.lost);
    await new Promise(r => setTimeout(r, 700));
  }
}
function showUpdate(update) {
  app.update = update;
  parts.update.hidden = !update;
  if (!update) return;
  const {phase, version} = update;
  parts.updateText.textContent = fmt(T.update[phase], {version});
  parts.updateGo.hidden = phase === "loading" || phase === "ready" || phase === "manual";
  parts.updateGo.textContent = phase === "failed" ? T.update.retry : T.update.go;
  if (phase === "ready") cover(T.update.ready);
}
async function renew() {
  if (!await save()) return;            // the new version would start with the roster before the change
  await guarded(post("update"));
}
function finish(message) {
  over = true;
  cover(message);
}
function shut(on) {
  for (const el of root.querySelectorAll(".shell")) el.inert = on;
  if (on) document.getElementById("toast").hidden = true;     // its button would take a change back
}
function cover(message) {
  document.body.classList.add("over");
  shut(true);
  parts.over.textContent = message;
  parts.over.hidden = false;
  parts.over.focus();
}

const pageOf = hash => hash === "#result" || hash === "#boss" && withBosses ? hash.slice(1) : "roster";
function show() {
  const page = pageOf(location.hash), moved = page !== app.page;
  app.page = page;
  roster.el.hidden = page !== "roster";
  result.el.hidden = page !== "result";
  if (page === "boss" && !bosses) result.el.after((bosses = createResult(app, true)).el);
  if (bosses) bosses.el.hidden = page !== "boss";
  parts.dock.hidden = page !== "roster";
  for (const a of parts.nav.children) {
    if (a.dataset.page === page) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  update();
  if (page !== "roster") app.plan();
  else if (moved) ++planRequest;
  if (moved) {
    scrollTo(0, 0);
    document.getElementById(page + "-title").focus({preventScroll: true});
  }
}
function update() {
  const n = app.owned.size;
  parts.count.textContent = fmt(T.nav.count, {n, g: app.gear.size});
  const ask = app.way === "custom" ? app.check.size : 0;
  parts.chosen.textContent = fmt(T.roster.chosen, {n}) + (ask ? ` · ${fmt(T.scan.asks, {n: ask})}` : "");
  parts.items.textContent = fmt(T.tracked.dock, {n: app.gear.size});
  parts.unlock.checked = app.voidUnlocked;
  parts.go.disabled = !n;
  if (app.page === "roster") roster.update(); else seen().update();
}

function build(info, boot) {
  parts = {
    count: h("small"), chosen: h("strong"), over: h("div.over-note", {role: "alert", tabindex: "-1", hidden: true}),
    unlock: h("input", {type: "checkbox", role: "switch", onchange: e => app.unlockVoid(e.target.checked)}),
    items: h("button.quiet.to-items", {type: "button", onclick: () => app.toGear()}),
    go: h("button.primary", {type: "button", onclick: () => app.go("result")}, T.roster.go),
    updateText: h("p", {role: "status"}), updateGo: h("button.quiet", {type: "button", onclick: renew}),
    saveFailed: h("p.strip.bad", {role: "alert", hidden: true}, T.notice.saveFailed)
  };
  parts.nav = h("nav.steps", {"aria-label": T.nav.label},
    h("a", {href: "#roster", "data-page": "roster"}, h("b", "1"), h("span", h("span", T.nav.roster), parts.count)),
    h("a", {href: "#result", "data-page": "result"}, h("b", "2"), T.nav.result),
    withBosses ? h("a", {href: "#boss", "data-page": "boss"}, h("b", "3"), T.nav.boss) : null);
  parts.dock = h("div.dock", h("div", h("div.dock-info", parts.chosen, h("small", T.roster.need)), parts.items,
    h("label.switch", parts.unlock, h("span.track"), T.roster.void), parts.go));
  parts.update = h("div.strip.update", {hidden: true}, parts.updateText, parts.updateGo);
  const notice = boot.notice && h("div.strip", {role: "alert"}, h("div", h("p", T.notice[boot.notice.code] ?? T.notice.salvaged),
    boot.notice.file ? h("small", fmt(T.notice.file, {file: boot.notice.file})) : null),
    h("button.quiet", {type: "button", onclick: () => { notice.remove(); guarded(post("notice")); }}, T.notice.ok));
  scan = createScan(app);
  roster = createRoster(app, scan);
  result = createResult(app);
  root.replaceChildren(
    h("a.skip.shell", {href: "#", onclick: e => { e.preventDefault(); document.getElementById(app.page + "-title").focus(); }}, T.app.skip),
    h("header.banner.shell", h("div.wrap",
      h("picture.mark", h("source", {media: "(max-width: 640px)", srcset: "/img/icon_32.png"}), h("img", {src: "/img/icon_48.png", alt: ""})),
      h("h1", {"aria-label": T.app.name}, h("small", T.app.bannerSmall), h("span", T.app.bannerLarge), h("i", T.app.bannerNote)),
      h("img.arisia", {src: "/img/banner_arisia.webp", alt: "", width: "1007", height: "622"}))),
    h("div.bar.shell", h("div.wrap", parts.nav, h("div.bar-end", h("button.quiet.notes", {type: "button", onclick: releaseDialog}, T.releases.open),
      h("button.quiet.quit", {type: "button", onclick: quit}, T.app.quit), languages()))),
    h("main.wrap.shell", info.fake ? h("p.strip.fake", icon("alert"), T.app.fake) : null, parts.update, notice, parts.saveFailed, roster.el, result.el,
      h("p.version", h("button.notes", {type: "button", onclick: releaseDialog}, T.releases.open), languages(), h("span", fmt(T.app.version, {version: lang === "ko" ? info.version : releases.versions[0].label})))),
    parts.dock, h("div#toast", {role: "status", hidden: true}), parts.over);
  parts.dock.classList.add("shell");
}
// Each language by its own name, in every language. Everything is saved before the page comes again in the other one.
const languages = () => h("div.segments.langs", {role: "group", "aria-label": "언어 · 言語"}, [["ko", "한국어"], ["ja", "日本語"]].map(([code, name]) =>
  h("button", {type: "button", lang: code, "aria-pressed": String(code === lang), onclick: () => speak(code)}, name)));
async function speak(code) {
  if (code === lang || !await save()) return;
  if (await guarded(post("lang", {lang: code}))) location.reload();
}
// What is in this version: offline, from web/data/releases.json.
function releaseDialog() {
  const close = h("button.primary", {type: "submit"}, T.releases.close);
  const dialog = h("dialog.releases", {"aria-labelledby": "releases-title", onclose: () => dialog.remove()},
    h("form", {method: "dialog"},
      h("h2#releases-title", T.releases.title),
      h("section.inside", h("h3", T.releases.inside), h("p", fmt(T.releases.newest, {name: nameOf(releases.newest), n: people.size})),
        releases.missing.map(({name, date}) => {
          const [, m, d] = date.split("-").map(Number);
          return h("p", fmt(T.releases.missing, {date: fmt(T.releases.date, {m, d}), name, topic: topic(name)}));
        })),
      releases.versions.map(v => h("section", h("h3", v.label), h("ul", v.items.map(item => h("li", item))))),
      h("div.actions", close)));
  document.body.append(dialog);
  dialog.showModal();
  close.focus({preventScroll: true});
}
async function quit() {
  shut(true);           // what is clicked from here on could not be saved any more
  try {
    do { if (!await save()) return; } while (dirty || sending);        // changed without a click, or by one just before
    if (await guarded(post("quit"))) finish(T.notice.closed);
  } finally {
    if (!document.body.classList.contains("over")) {                   // not closed: a save failed, or nobody answered
      shut(false);
      root.querySelector(".quit").focus({preventScroll: true});
    }
  }
}

// The roster of v0.1.2 lives in this browser, at the same address.
async function takeOver() {
  try {
    const old = JSON.parse(localStorage.getItem("dotabyss.combo.2"));
    return old && await post("legacy", old);
  } catch { return null; }
}

try {
  await loadData();
  root.textContent = T.app.loading;
  const info = await status();
  let boot = await post("boot");
  const old = boot.first && await takeOver();
  if (old) boot = old;
  adopt(boot.profile);
  rev = boot.rev;
  planned = signature();
  app.cards = boot.state.cards;
  app.paused = boot.state.paused;
  app.slow = boot.state.slow;
  app.busy = boot.state.busy;
  app.levels = boot.levels;
  app.points = boot.affection;
  withBosses = boot.bosses && !!T.boss;
  build(info, boot);
  showUpdate(boot.update);
  addEventListener("hashchange", show);
  // The old roster has no breakthroughs: its first page is the one where they can be scanned.
  if (!location.hash && app.owned.size && !(old && app.blank())) history.replaceState(null, "", "#result");
  app.page = pageOf(location.hash);
  show();
  listen();
} catch (err) {
  console.error(err);
  root.setAttribute("role", "alert");
  root.textContent = T.app?.loadFailed ?? (lang === "ja" ? "画面を読み込めませんでした。アプリをもう一度起動してください。" :
    "화면을 불러오지 못했어요. 프로그램을 다시 실행해 주세요.");
}
