// Step 1: tick the owned characters.
import {T, COMMA, people, tracked, releases, fmt, nameOf, h, icon, itemPicture, portrait, stageText, toast, post} from "./util.js";
import {stageBar, createChoice, digitOf} from "./stages.js";

const LANES = ["front", "back", "assist"], RARITIES = ["SSR", "SR", "R"];
const INITIALS = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ";
// One spelling: small letters, no brackets; half-width and hiragana as ordinary katakana.
const flat = s => s.replace(/[\uff01-\uff9f]+/g, x => x.normalize("NFKC")).toLowerCase().replace(/[\s【】()]/g, "")
  .replace(/[\u3041-\u3096]/g, x => String.fromCharCode(x.charCodeAt(0) + 0x60));
const initials = s => [...s].map(ch => {
  const n = ch.charCodeAt(0) - 0xac00;
  return n >= 0 && n < 11172 ? INITIALS[Math.floor(n / 588)] : ch;
}).join("");

export function matches(c, query) {
  const q = flat(query);
  if (!q) return true;
  return c.find.some(n => flat(n).includes(q) || (/^[ㄱ-ㅎ]+$/.test(q) && initials(flat(n)).includes(q)));
}

export function createRoster(app, scan) {
  let query = "", lane = "all";
  // What a click on a character does. "one": opens the choice for it; "own": owned or not; "set": picks it, one value for many.
  let tool = "own", was = null, anchor = null;
  const picked = new Set();
  const tiles = new Map(), groups = [];

  const search = h("input#search", {type: "search", placeholder: T.roster.searchHint, autocomplete: "off", spellcheck: "false",
    "aria-label": T.roster.search, oninput: () => { query = search.value; update(); },
    onkeydown: e => { if (e.key === "Escape" && search.value) { e.preventDefault(); reset(); } }});
  const clear = h("button.clear", {type: "button", "aria-label": T.roster.clear, hidden: true, onclick: reset}, icon("close"));
  const lanes = h("div.segments", {role: "group", "aria-label": T.roster.filter}, ["all", ...LANES].map(l =>
    h("button", {type: "button", "data-lane": l, "aria-pressed": String(l === lane), onclick: () => narrow(l)}, T.lane[l])));
  function narrow(l) {
    lane = l;
    for (const b of lanes.children) b.setAttribute("aria-pressed", String(b.dataset.lane === l));
    update();
  }
  const none = h("p.none", {hidden: true}, T.roster.none);

  function reset() { search.value = query = ""; update(); search.focus(); }

  function tile(c) {
    const el = h("button.tile", {type: "button", tabindex: "-1", "aria-pressed": "false", "data-id": c.id,
      "aria-label": fmt(T.roster.tile, {name: c.name, rarity: c.rarity, lane: T.lane[c.lane]}),
      onclick: e => {
        rove(el);
        if (tool === "one") choice.open(c.id, el, e.detail > 0);
        else if (tool === "set") pick(c.id, e.shiftKey);
        else app.own([c.id], !app.owned.has(c.id));
      }},
      portrait(c.id), h("span.stage"), h("span.doubt", T.stage.check), h("span.tick", icon("check")), h("span.name", c.name));
    tiles.set(c.id, el);
    return el;
  }

  // One tab stop per rarity; arrows move inside it by position on the screen.
  function rove(el) {
    const group = el.closest(".rarity");
    for (const b of group.querySelectorAll(".tile[tabindex='0']")) b.tabIndex = -1;
    el.tabIndex = 0;
  }
  function move(e) {
    const from = e.target.closest(".tile");
    if (!from || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const all = [...from.closest(".rarity").querySelectorAll(".tile:not([hidden])")], at = all.indexOf(from);
    let to;
    if (e.key === "Home") to = all[0];
    else if (e.key === "End") to = all.at(-1);
    else if (e.key === "ArrowLeft") to = all[at - 1];
    else if (e.key === "ArrowRight") to = all[at + 1];
    else {
      const a = from.getBoundingClientRect(), down = e.key === "ArrowDown";
      const rows = all.map(el => [el, el.getBoundingClientRect()])
        .filter(([, r]) => down ? r.top > a.top + 8 : r.top < a.top - 8);
      const near = down ? Math.min(...rows.map(([, r]) => r.top)) : Math.max(...rows.map(([, r]) => r.top));
      to = rows.filter(([, r]) => Math.abs(r.top - near) < 8)
        .sort((x, y) => Math.abs(x[1].left - a.left) - Math.abs(y[1].left - a.left))[0]?.[0];
    }
    if (to) { rove(to); to.focus(); }
  }

  // Typing breakthroughs: pick characters, then one value for all of them.
  const visible = () => groups.flatMap(g => g.shown);
  const inOrder = () => [...el.querySelectorAll(".tile:not([hidden])")].filter(b => b.offsetParent).map(b => Number(b.dataset.id));
  function pick(id, range) {
    const on = !picked.has(id), all = inOrder(), from = all.indexOf(anchor), to = all.indexOf(id);
    const ids = range && from >= 0 ? all.slice(Math.min(from, to), Math.max(from, to) + 1) : [id];
    for (const i of ids) (range || on) ? picked.add(i) : picked.delete(i);
    anchor = id;
    update();
  }
  function pickMany(ids, on) {
    for (const id of ids) on ? picked.add(id) : picked.delete(id);
    update();
  }
  function assign(n) {
    const ids = [...picked], undo = app.memory(ids);
    picked.clear();
    app.setStages(ids.map(id => [id, n]));
    toast(fmt(T.stage.applied, {n: ids.length, value: stageText(n)}), {label: T.roster.undo, run: undo});
  }
  // One character. A doubtful one leaves the list at the top, and the next doubtful one is ready.
  const nextTile = id => { const all = inOrder(); return tiles.get(all[all.indexOf(id) + 1] ?? all[0]); };
  function put(id, n, from) {
    const next = app.check.has(id) ? nextTile(id) : null;
    n === null ? app.own([id], false) : app.setStages([[id, n]]);
    if (from !== tiles.get(id)) return from.focus({preventScroll: true});       // chosen in the summary of the scan
    const to = next && app.check.has(Number(next.dataset.id)) ? next : tiles.get(id);
    rove(to);
    to.focus({preventScroll: to !== next});
  }
  const choice = createChoice(app, put);
  app.pick = (id, from, mouse) => { if (!app.owned.has(id)) app.own([id], true); choice.open(id, from, mouse); };
  function fill() {
    const ids = [...app.owned], undo = app.memory(ids);
    app.setStages(ids.map(id => [id, people.get(id).base]));
    toast(fmt(T.stage.filled, {n: ids.length}), {label: T.roster.undo, run: undo});
  }
  document.addEventListener("keydown", e => {
    if (app.page !== "roster" || tool === "own" || e.target.closest("input, textarea, select, dialog, .choice")) return;
    const digit = digitOf(e);
    if (e.key === "Escape" && picked.size) return pickMany([...picked], false);
    if (digit === undefined || e.repeat) return;
    const on = document.activeElement?.closest(".tile");
    if (picked.size) assign(digit);
    else if (on) {                          // no mouse: type along the row, one key for each character
      const id = Number(on.dataset.id), next = nextTile(id);
      app.setStages([[id, digit]]);
      rove(next);
      next.focus();
    } else return;
    e.preventDefault();
  });

  function bulk(group, on) {
    if (tool === "set") return pickMany(group.shown, on);
    const ids = group.shown.filter(id => app.owned.has(id) !== on);
    if (!ids.length) return;
    const undo = app.memory(ids);
    app.own(ids, on);
    toast(fmt(on ? T.roster.turnedOn : T.roster.turnedOff, {n: ids.length}),
      {label: T.roster.undo, run: undo});
  }

  const sections = RARITIES.map(rarity => {
    const list = [...people.values()].filter(c => c.rarity === rarity);
    const group = {rarity, list, shown: list.map(c => c.id)};
    group.count = h("span.count");
    group.on = h("button.quiet", {type: "button", onclick: () => bulk(group, true)});
    group.off = h("button.quiet", {type: "button", onclick: () => bulk(group, false)});
    group.lanes = LANES.map(l => {
      const own = list.filter(c => c.lane === l);
      return h("div.lane-group", {role: "group", "aria-label": `${rarity} ${T.lane[l]}`},
        h("h4", T.lane[l]), h("div.tiles", own.map(tile)));
    });
    // Where a new character would stand: up to whom this version goes.
    const upTo = rarity === "SSR" ? h("small.up-to", fmt(T.roster.upTo, {name: nameOf(releases.newest)})) : null;
    group.el = h("section.rarity", {onkeydown: move},
      h("header", h("h3", rarity), group.count, upTo, h("div.bulk", group.on, group.off)), group.lanes);
    groups.push(group);
    return group.el;
  });

  // Doubtful characters stand first, in a section of their own.
  const doubts = h("div.tiles"), doubtCount = h("span.count");
  const doubtBox = h("section.rarity.doubts", {onkeydown: move, "aria-labelledby": "doubts-title"},
    h("header", h("h3#doubts-title", T.stage.checkTitle), doubtCount), h("p", T.stage.checkHelp), doubts);
  let placed = "";
  function place() {
    const ask = app.way === "custom" ? [...people.keys()].filter(id => app.check.has(id)) : [], key = ask.join();
    doubtCount.textContent = fmt(T.roster.people, {n: ask.length});
    if (key === placed) return;
    placed = key;
    const up = new Set(ask), focus = document.activeElement;
    for (const [id, tile] of tiles) if (doubts.contains(tile) !== up.has(id)) tile.tabIndex = -1;
    for (const g of groups) g.lanes.forEach((lane, k) => lane.querySelector(".tiles").replaceChildren(
      ...g.list.filter(c => c.lane === LANES[k] && !up.has(c.id)).map(c => tiles.get(c.id))));
    doubts.replaceChildren(...ask.map(id => tiles.get(id)));
    if (focus?.classList.contains("tile")) focus.focus({preventScroll: true});
  }

  function filter() {
    clear.hidden = !query;
    const narrowed = !!query.trim() || lane !== "all";
    let total = 0;
    for (const g of groups) {
      g.shown = g.list.filter(c => (lane === "all" || c.lane === lane) && matches(c, query) &&
        (tool !== "set" || app.owned.has(c.id))).map(c => c.id);
      const shown = new Set(g.shown);
      for (const c of g.list) tiles.get(c.id).hidden = !shown.has(c.id);
      for (const el of g.lanes) el.hidden = !el.querySelector(".tile:not([hidden])");
      g.el.hidden = !g.el.querySelector(".tile:not([hidden])");
      total += g.shown.length;
      const n = g.shown.length, words = tool === "set" ? [T.stage.groupOn, T.stage.groupOff] :
        narrowed ? [fmt(T.roster.shownOn, {n}), fmt(T.roster.shownOff, {n})] : [T.roster.allOn, T.roster.allOff];
      [g.on.textContent, g.off.textContent] = words;
      for (const b of [g.on, g.off]) b.setAttribute("aria-label", fmt(T.roster.bulkLabel, {rarity: g.rarity, action: b.textContent}));
      const stop = g.el.querySelector(".tile[tabindex='0']");
      if (!stop || stop.hidden) {
        if (stop) stop.tabIndex = -1;
        const first = g.el.querySelector(".tile:not([hidden])");
        if (first) first.tabIndex = 0;
      }
    }
    doubtBox.hidden = !doubts.querySelector(".tile:not([hidden])");
    const stop = doubts.querySelector(".tile[tabindex='0']");
    if (!stop || stop.hidden) {
      if (stop) stop.tabIndex = -1;
      if (!doubtBox.hidden) doubts.querySelector(".tile:not([hidden])").tabIndex = 0;
    }
    none.hidden = total > 0;
    none.textContent = tool === "set" && !app.owned.size ? T.stage.empty : T.roster.none;
    for (const id of picked) if (tiles.get(id).hidden) picked.delete(id);      // never change what is not visible
  }

  const bar = stageBar({assign, pickAll: () => pickMany(visible(), true), pickNone: () => pickMany([...picked], false)});
  const ways = h("div.segments.ways", {role: "group", "aria-labelledby": "way-title"}, ["custom", "default"].map(w =>
    h("button", {type: "button", "data-way": w, onclick: () => { if (w !== app.way) app.setWay(w); }}, T.stage[w])));
  const wayHelp = h("p"), fillButton = h("button.quiet.fill", {type: "button", onclick: fill}, T.stage.fill);
  // The way changes with the result of the scan: whoever cancels keeps the way that was chosen.
  const read = how => { if (app.way === "custom") tool = "one"; update(); how(); };
  const scanButton = h("button.primary.scan-game", {type: "button", onclick: () => read(scan.game)});
  const pictures = () => h("button.quiet.scan-pictures", {type: "button", onclick: () => read(scan.pictures)}, T.pictures.open);
  const picturesButton = pictures(), reading = h("div.reading", scanButton, picturesButton, fillButton);
  // Until there is a value: the first thing to see. Everything below works beside it.
  const lead = h("section.lead", {"aria-labelledby": "lead-title"}, h("img", {src: "/img/icon_48.png", alt: ""}),
    h("div", h("h3#lead-title", T.lead.title), h("p", T.lead.how), h("small", T.lead.byHand)),
    h("div.lead-go", h("button.scan-first", {type: "button", onclick: () => read(scan.game)}, T.scan.start), pictures()));
  const way = h("section.way", h("h3#way-title", T.stage.title), ways, wayHelp, reading);
  // The same kind of choice: it holds for every character and for both result pages.
  const steps = h("div.segments.steps-of", {role: "group", "aria-labelledby": "affection-title"}, Object.keys(app.points ?? {}).map(Number).map(n =>
    h("button", {type: "button", "data-affection": n, onclick: () => { if (n !== app.affection) app.setAffection(n); }}, n)));
  const affectionHelp = h("p"), affection = h("section.way.affection", {hidden: !app.points}, h("h3#affection-title", T.affection.title), steps, affectionHelp);
  const intro = h("p"), faster = h("p.faster", T.roster.faster);
  const tools = h("div.segments.tools", {role: "group", "aria-label": T.stage.tool}, ["one", "own", "set"].map(t =>
    h("button", {type: "button", "data-tool": t, onclick: () => { tool = t; picked.clear(); update(); }}, T.stage[t])));

  const items = new Map(tracked.map(g => [g.code, h("button.item", {type: "button", "aria-pressed": "false", "data-code": g.code,
    onclick: () => app.track([g.code], !app.gear.has(g.code))}, itemPicture(g.code), h("span.tick", icon("check")), h("span.name", g.name))]));
  const itemCount = h("span.count"), [itemsOn, itemsOff] = [true, false].map(on => h("button.quiet", {type: "button",
    onclick: () => app.track(tracked.map(g => g.code), on)}, on ? T.roster.allOn : T.roster.allOff));
  const block = h("section.rarity.items", {"aria-labelledby": "items-title"},
    h("header", h("h3#items-title", {tabindex: "-1"}, T.tracked.title), itemCount, h("div.bulk", itemsOn, itemsOff)), h("p", T.tracked.help),
    h("div.tiles", [...items.values()]));
  // The section stands below everybody: this button is always at hand.
  const jumpText = h("span.long"), jumpShort = h("span.short"), jump = h("button.quiet.to-gear", {type: "button", onclick: () => app.toGear()}, icon("gear"), jumpText, jumpShort);
  const copy = h("button.quiet.code-copy", {type: "button", onclick: () => copyCode(app)}, T.import.copy);

  const toolbar = h("div.toolbar", h("div.search", icon("search"), search, clear), lanes, jump, tools, bar.el);
  const el = h("section#page-roster", {"aria-labelledby": "roster-title"},
    h("div.intro", h("div", h("h2#roster-title", {tabindex: "-1"}, T.roster.title), intro, faster),
      h("div.codes", copy, h("button.quiet.import-open", {type: "button", onclick: () => importDialog(app, scan)}, T.roster.import))),
    lead, way, affection, scan.box, toolbar,
    doubtBox, sections, none, block, choice.el);

  function update() {
    const custom = app.way === "custom", first = custom && !app.scanned && !app.stages.size;
    if (custom !== was) tool = custom ? "one" : "own";
    was = custom;
    if (tool !== "set") picked.clear();
    intro.textContent = custom ? T.stage.introSaved : T.roster.intro;
    el.dataset.tool = tool;
    for (const b of ways.children) b.setAttribute("aria-pressed", String(b.dataset.way === app.way));
    for (const b of tools.children) b.setAttribute("aria-pressed", String(b.dataset.tool === tool));
    wayHelp.textContent = custom ? T.stage.customHelp : T.basis.breakthroughHelp;
    for (const b of steps.children) b.setAttribute("aria-pressed", String(Number(b.dataset.affection) === app.affection));
    if (app.points) affectionHelp.textContent = fmt(T.affection.help, {n: app.points[app.affection]});
    lead.hidden = !first;
    affection.hidden = first || !app.points;                // the first page is full: it comes with the first value
    way.classList.toggle("small", first || !custom);        // the one-line tools, or only what is left of them
    intro.hidden = scanButton.hidden = first;
    picturesButton.hidden = first || !custom;
    fillButton.hidden = tools.hidden = !custom;
    scanButton.className = `${app.scanned ? "quiet" : "primary"} scan-game`;       // everything is saved: another scan is the exception
    scanButton.textContent = app.scanned ? T.scan.again : T.scan.start;
    fillButton.disabled = !app.owned.size;
    bar.el.hidden = tool !== "set";
    place();
    filter();
    scan.draw();
    bar.update(picked.size, visible().length);
    for (const [code, b] of items) b.setAttribute("aria-pressed", String(app.gear.has(code)));
    itemCount.textContent = fmt(T.tracked.count, {n: app.gear.size, max: items.size});
    jumpText.textContent = fmt(T.tracked.jump, {n: app.gear.size, max: items.size});
    jumpShort.textContent = fmt(T.tracked.jumpShort, {n: app.gear.size, max: items.size});
    copy.disabled = !app.owned.size;
    for (const [id, b] of tiles) {
      const on = String((tool === "set" ? picked : app.owned).has(id)), c = people.get(id);
      if (b.getAttribute("aria-pressed") !== on) b.setAttribute("aria-pressed", on);
      const ask = custom && app.check.has(id);
      const value = !custom || !app.owned.has(id) ? "" : ask && !app.stages.has(id) ? T.stage.question : stageText(app.stageOf(id)), badge = b.querySelector(".stage");
      if (badge.textContent !== value) {
        badge.textContent = value;
        badge.classList.toggle("zero", !app.stageOf(id));
      }
      b.classList.toggle("ask", ask);
      const label = fmt(T.roster.tile, {name: c.name, rarity: c.rarity, lane: T.lane[c.lane]});
      b.setAttribute("aria-label", [label, value, ask ? T.stage.check : ""].filter(Boolean).join(COMMA));
    }
    for (const g of groups)
      g.count.textContent = fmt(T.roster.count, {n: g.list.filter(c => app.owned.has(c.id)).length, max: g.list.length});
  }
  update();

  // Below the pinned row, whatever stands in it now.
  function toGear(near) {
    block.style.scrollMarginTop = `${parseFloat(getComputedStyle(toolbar).top) + toolbar.getBoundingClientRect().height + 8}px`;
    block.scrollIntoView({block: "start", behavior: near ? "smooth" : "instant"});
    document.getElementById("items-title").focus({preventScroll: true});
  }

  // Everybody of one lane, also who is not owned: whoever is missing can be ticked at once.
  function toLane(l) {
    if (tool === "set") tool = app.way === "custom" ? "one" : "own";
    search.value = query = "";
    narrow(l);
    const first = [doubtBox, ...groups.map(g => g.el)].find(e => !e.hidden);
    first.style.scrollMarginTop = `${parseFloat(getComputedStyle(toolbar).top) + toolbar.getBoundingClientRect().height + 8}px`;
    first.scrollIntoView({block: "start", behavior: "instant"});
    lanes.querySelector(`[data-lane=${l}]`).focus({preventScroll: true});
  }

  return {el, search, update, toGear, toLane, scan: () => read(scan.game)};
}

async function copyCode(app) {
  if (!await app.save()) return toast(T.notice.saveFailed);      // the code would be of the roster before
  let code;
  try { code = (await post("code")).code; } catch { return toast(T.notice.requestFailed); }
  try {
    await navigator.clipboard.writeText(code);
    toast(T.import.copied);
  } catch {                       // the browser refused: show it for copying by hand
    const field = h("textarea#code-out", {rows: "3", readonly: true, "aria-labelledby": "code-title"}, code);
    const dialog = h("dialog", {"aria-labelledby": "code-title", onclose: () => dialog.remove()},
      h("h2#code-title", T.import.byHand), field,
      h("div.actions", h("button.quiet", {type: "button", onclick: () => dialog.close()}, T.import.cancel)));
    document.body.append(dialog);
    dialog.showModal();
    field.select();
  }
}

// A code with values replaces the present ones. A code without any leaves the typed values alone.
const typed = code => code.breakthrough_mode === "custom" || Object.keys(code.breakthroughs).length > 0;

function importDialog(app, scan) {
  let found = null;
  const field = h("textarea#code", {rows: "3", spellcheck: "false", oninput: () => { found = null; show(); }});
  const message = h("p.message", {role: "status"});
  const main = h("button.primary", {type: "submit"});
  const dialog = h("dialog", {"aria-labelledby": "import-title", onclose: () => dialog.remove()},
    h("form", {method: "dialog", onsubmit: submit},
      h("h2#import-title", T.import.title), h("p", T.import.help),
      h("label", {for: "code"}, T.import.field), field, message,
      h("div.actions", h("button.quiet", {type: "button", onclick: () => dialog.close()}, T.import.cancel), main)));

  function show(text = "", bad = false) {
    message.replaceChildren(...[text].flat().filter(Boolean).map(t => h("span", t)));
    message.classList.toggle("bad", bad);
    main.textContent = found ? T.import.apply : T.import.check;
  }
  async function submit(e) {
    e.preventDefault();
    if (found) {
      const covered = new Set(found.covered), keep = [...app.owned].filter(id => !covered.has(id));
      const values = new Map(app.stages);
      if (typed(found)) for (const id of found.owned) values.set(id, found.breakthroughs[id] ?? 0);
      scan.clear();
      app.replace([...found.owned, ...keep], found.tracked_gear, found.breakthrough_mode ?? app.way, values);
      toast(fmt(T.import.done, {n: found.owned.length}));
      return dialog.close();
    }
    if (main.disabled) return;
    const raw = field.value;
    main.disabled = true;
    try {
      const checked = await post("import", {code: raw});
      if (field.value !== raw || !dialog.open) return;
      found = checked;
      const covered = new Set(found.covered), extra = [...people.values()].filter(c => !covered.has(c.id));
      show([fmt(T.import.found, {n: found.owned.length}),
        found.has_gear ? fmt(T.import.gear, {n: found.tracked_gear.length}) : T.import.noGear,
        extra.length ? fmt(T.import.extra, {names: extra.map(c => c.name).join(COMMA)}) : "",
        !found.breakthrough_mode ? T.import.stagesNone : found.breakthrough_mode === "default" ? T.import.stagesDefault : "",
        typed(found) ? fmt(T.import.stages, {n: found.owned.filter(id => found.breakthroughs[id]).length}) : ""]);
    } catch (err) {
      if (field.value !== raw || !dialog.open) return;
      found = null;
      show(err.status === 400 ? T.import.invalid : T.notice.requestFailed, true);
    } finally {
      main.disabled = false;
    }
  }
  show();
  document.body.append(dialog);
  dialog.showModal();
}
