// Breakthroughs: the bar for several characters at once, and the small choice for one character.
import {T, people, fmt, h, stageText} from "./util.js";

export const LEVELS = Array.from({length: 10}, (_, n) => n);
// The digit of a key, also while a Korean input method is on. Undefined for every other key.
export function digitOf(e) {
  if (e.ctrlKey || e.altKey || e.metaKey) return undefined;
  const found = /^(\d)$/.exec(e.key) ?? (e.key === "Process" ? /^(?:Digit|Numpad)(\d)$/.exec(e.code) : null);
  return found ? Number(found[1]) : undefined;
}

// Buttons 0..9 for the picked characters. The roster decides which characters are picked.
export function stageBar({assign, pickAll, pickNone}) {
  const digits = LEVELS.map(n => h("button", {type: "button", "data-level": n, onclick: () => assign(n)}, n ? String(n) : T.stage.zero));
  const text = h("span.picked", {role: "status"}), all = h("button.quiet", {type: "button", onclick: pickAll}),
    none = h("button.quiet", {type: "button", onclick: pickNone}, T.stage.pickNone);
  const el = h("div.stagebar", text, h("div.segments.levels", {role: "group", "aria-label": T.stage.values}, digits), all, none);
  return {el, update(picked, shown) {
    text.textContent = picked ? fmt(T.stage.picked, {n: picked}) : T.stage.hint;
    for (const b of [...digits, none]) b.disabled = !picked;
    all.textContent = fmt(T.stage.pickAll, {n: shown});
    all.disabled = !shown;
  }};
}

// One character: a click on the card, then 명함, 1..9 or "not owned". choose(id, value or null).
export function createChoice(app, choose) {
  let id = null, tile = null, closed = [null, 0];
  const name = h("strong#choice-title"), note = h("small"), picture = h("img", {alt: T.scan.crop});
  const buttons = [...LEVELS.map(n => h("button", {type: "button", "data-choice": n, onclick: () => take(n)}, stageText(n))),
    h("button.off", {type: "button", "data-choice": "none", onclick: () => take(null)}, T.stage.notOwned)];
  const el = h("div.choice", {popover: "auto", role: "dialog", "aria-labelledby": "choice-title", onkeydown: key},
    picture, h("div.choice-body", name, note, h("div.levels-grid", buttons)));
  const isOpen = () => el.matches(":popover-open");
  el.addEventListener("beforetoggle", e => { if (e.newState === "closed") closed = [id, performance.now()]; });
  const reposition = () => { if (isOpen()) place(); };
  addEventListener("scroll", reposition, {passive: true});
  addEventListener("resize", reposition);

  function place() {                        // beside its card, inside the window
    const a = tile.getBoundingClientRect(), b = el.getBoundingClientRect();
    if (a.bottom < 0 || a.top > innerHeight) return el.hidePopover();
    el.style.left = `${Math.max(8, Math.min(innerWidth - b.width - 8, a.left + a.width / 2 - b.width / 2))}px`;
    el.style.top = `${a.bottom + b.height + 12 < innerHeight ? a.bottom + 4 : Math.max(8, a.top - b.height - 4)}px`;
  }
  function take(n) {
    el.hidePopover();
    closed = [null, 0];
    choose(id, n, tile);
  }
  function key(e) {
    const n = digitOf(e), at = buttons.indexOf(document.activeElement);
    const step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -5, ArrowDown: 5}[e.key];
    if (n !== undefined) { if (!e.repeat) take(n); }
    else if (e.key === "Escape") { el.hidePopover(); closed = [null, 0]; tile.focus(); }
    else if (step) buttons[Math.min(buttons.length - 1, Math.max(0, at + step))].focus();
    else return;
    e.preventDefault();
    e.stopPropagation();
  }
  return {el, open(who, from, mouse) {
    if (mouse && closed[0] === who && performance.now() - closed[1] < 300) return from.focus();       // this click closed it
    id = who;
    tile = from;
    const own = app.owned.has(id), ask = app.check.has(id), known = app.stages.has(id) || !ask, crop = ask && app.crops.get(id);
    name.textContent = people.get(id).name;
    note.textContent = !ask ? "" : known ? T.stage.confirm : T.stage.unread;
    picture.hidden = !crop;
    if (crop) picture.src = crop; else picture.removeAttribute("src");
    const now = !own ? "none" : known ? String(app.stageOf(id)) : null;
    for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.choice === now));
    el.showPopover();
    place();
    (buttons.find(b => b.getAttribute("aria-pressed") === "true") ?? buttons[0]).focus();
  }};
}
