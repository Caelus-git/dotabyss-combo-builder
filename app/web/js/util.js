// Shared helpers: text, DOM, data, server calls.
// The server writes the language into index.html. Ids, codes, card names and saved files never depend on it.
export const lang = document.documentElement.lang === "ja" ? "ja" : "ko";
export const COMMA = lang === "ja" ? "、" : ", ";
export let releases;
export let T = {}, people = new Map(), gearNames = {}, gearPictures = {}, tracked = [], token = "";

export async function loadData() {
  const get = async url => {
    const res = await fetch(url, {cache: "no-store"});
    if (!res.ok) throw Error(url);
    return res.json();
  };
  const ja = lang === "ja", [text, chars, gear, notes, names, items] = await Promise.all([get(ja ? "/ja/strings.json" : "/strings.json"),
    get("/data/characters.json"), get("/data/equipment.json"), get(ja ? "/ja/releases.json" : "/data/releases.json"),
    get("/ja/characters.json"), ja ? get("/ja/equipment.json") : {}]);
  releases = notes;
  T = text;
  // `find`: a character is found by the name in either language.
  people = new Map(chars.characters.map(c => [c.id, {...c, name: ja ? names[c.id] ?? c.name : c.name,
    find: [c.name, ...c.alias, names[c.id] ?? ""]}]));
  gearNames = {...gear.names, ...items};
  // The file has them by the Korean name; here by number, like the names.
  gearPictures = Object.fromEntries(Object.entries(gear.names).map(([id, name]) => [id, gear.pictures?.[name]]).filter(([, code]) => code));
  tracked = gear.tracked.map(row => ({...row, name: items[row.code] ?? row.name}));
}

export async function status() {
  const res = await fetch("/api/status", {cache: "no-store"});
  if (!res.ok) throw Error("status");
  const data = await res.json();
  token = data.token;
  return data;
}

export async function post(path, body = {}, keepalive = false) {
  const res = await fetch("/api/" + path, {method: "POST", keepalive,
    headers: {"Content-Type": "application/json", "X-Note-Token": token}, body: JSON.stringify(body)});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(Error(path), {status: res.status, code: data.error});
  return data;
}

// This window, for the server: a scan ends with the window that started it.
export const WINDOW = Array.from(crypto.getRandomValues(new Uint32Array(3)), n => n.toString(36)).join("-");
export async function send(path, files) {
  const res = await fetch("/api/" + path, {method: "POST", body: new Blob(files), headers: {"Content-Type": "application/octet-stream",
    "X-Note-Token": token, "X-Note-Window": WINDOW, "X-Note-Sizes": files.map(f => f.size).join()}});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(Error(path), {status: res.status, code: data.error});
  return data;
}

export const fmt = (text, values = {}) => text.replace(/\{(\w+)\}/g, (_, k) => values[k] ?? "");

// 은 or 는, by the last letter of a Korean name. Japanese has only one.
export const topic = name => lang === "ja" ? "は" : (name.charCodeAt(name.length - 1) - 0xac00) % 28 > 0 ? "은" : "는";
export const stageText = n => n ? fmt(T.stage.some, {n}) : T.stage.zero;

export const nameOf = id => people.get(id)?.name ?? T.board.unknownCharacter;

// Text for a code. An unknown code never disappears: it gets the general sentence of its group.
export function codeText(group, code, values) {
  const known = !["title", "why", "general", "generalNoName", "retry"].includes(code) && Object.hasOwn(T[group], code);
  return fmt(known ? T[group][code] : T[group].general, values);
}

// h("div.card#id", {attrs}, ...children)
export function h(spec, attrs = {}, ...children) {
  const [, tag, rest] = /^([a-z0-9]+)(.*)$/i.exec(spec);
  const el = document.createElement(tag);
  for (const part of rest.match(/[.#][^.#]+/g) ?? []) {
    if (part[0] === ".") el.classList.add(part.slice(1)); else el.id = part.slice(1);
  }
  if (attrs instanceof Node || typeof attrs !== "object" || attrs === null || Array.isArray(attrs)) {
    children.unshift(attrs);
    attrs = {};
  }
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.classList.add(...v.split(" ").filter(Boolean));
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));
  return el;
}

const SHAPES = {
  gem: "M12 2 21 9 12 22 3 9Z M3 9h18 M12 2 8 9l4 13 4-13Z",
  check: "M5 12.5 10 17.5 19 7",
  search: "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13Z M15.5 15.5 21 21",
  gear: "M20.5 3.5H16L6.5 13l4.5 4.5L20.5 8Z M5 11.5l7.5 7.5 M8 16l-4.5 4.5",
  alert: "M12 3 22 20H2Z M12 9.5v5 M12 17.2v.3",
  info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z M12 11v5.5 M12 7.6v.3",
  close: "M6 6 18 18 M18 6 6 18"
};
export function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("icon");
  path.setAttribute("d", SHAPES[name]);
  svg.append(path);
  return svg;
}

export function portrait(id, size = 96) {
  const c = people.get(id);
  if (c?.icon) return h("img.face", {src: `/icons/${id}.webp`, alt: "", width: size, height: size, draggable: "false"});
  // No client icon yet: the first letter, never another picture.
  return h("span.face.noface", {"aria-hidden": "true"}, (c?.name ?? "?").replace(/^【.*?】\s*/, "")[0]);
}

// Remaining time in calm words. The estimate is smoothed; the shown step falls at once and rises only when the
// calculation is clearly slower for RISE seconds. feed() takes seconds or null, and returns the text.
export function countdown(now = () => performance.now() / 1000) {
  // While the first card starts its processes, its estimates fall from an hour to minutes. Nothing is shown until the
  // expected end has kept its place for SETTLE seconds.
  const SMOOTH = 4, RISE = 4, SETTLE = 4;
  let end = null, last = 0, shown = null, higher = null, since = 0, ends = [];
  const step = s => s < 10 ? 0 : s < 55 ? Math.round(s / 10) * 10 : Math.max(1, Math.round(s / 60)) * 60;
  return {
    reset() { end = shown = higher = null; ends = []; },
    feed(seconds) {
      if (seconds === null || seconds === undefined) { this.reset(); return ""; }
      const t = now(), goal = t + seconds;
      end = end === null ? goal : end + (goal - end) * (1 - Math.exp((last - t) / SMOOTH));
      last = t;
      const left = Math.max(0, end - t), next = step(left);
      if (shown === null) {
        ends.push([t, end]);
        while (ends.length > 1 && ends[1][0] <= t - SETTLE) ends.shift();
        const kept = Math.max(3, left * .12);
        if (ends[0][0] > t - SETTLE || ends.some(e => Math.abs(e[1] - end) > kept)) return "";
      }
      if (shown === null || next < shown) { shown = next; since = t; higher = null; }
      else if (shown && shown < 60 && t - since > shown) { shown = 0; higher = null; }    // the estimate stands still: no more promises
      else if (step(left * .85) > (shown || 50)) {
        higher ??= t;
        if (t - higher >= RISE) { shown = next; since = t; higher = null; }
      } else higher = null;
      return shown === 0 ? T.left.soon : shown < 60 ? fmt(T.left.seconds, {n: shown}) : fmt(T.left.minutes, {n: shown / 60});
    }
  };
}

export const itemPicture = code => h("img.face", {src: `/items/${code}.webp`, alt: "", width: 96, height: 96, draggable: "false"});

let toastTimer;
export function toast(message, action) {
  const box = document.getElementById("toast");
  clearTimeout(toastTimer);
  box.replaceChildren(h("span", message));
  if (action) box.append(h("button", {type: "button", onclick: () => { box.hidden = true; action.run(); }}, action.label));
  box.hidden = false;
  toastTimer = setTimeout(() => { box.hidden = true; }, action ? 9000 : 4000);
}
