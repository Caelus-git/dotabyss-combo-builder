// Reading the game's character list: the two dialogs, and putting the result into the grid.
import {T, COMMA, WINDOW, people, post, send, fmt, h, icon, portrait, stageText, toast} from "./util.js";

const KINDS = ["image/png", "image/jpeg", "image/webp"], MOST = 30, BYTES = 20 * 2 ** 20, ALL = 80 * 2 ** 20;
const rowText = gaps => gaps.map(([a, b]) => a === b ? fmt(T.scan.row, {a}) : fmt(T.scan.rows, {a, b})).join(COMMA);

/* Puts a checked result into the roster and returns the summary. Characters that were not seen leave the roster only
   when the reader says that the list was complete. Nothing is asked first; undo brings everything back.
   last: the summary of the part before, when a scan went on. What it said already is not said again, so what was
   corrected by hand in between stays, and undo still leads to before the first part. */
export function applyScan(app, found, last = null) {
  const undo = last?.undo ?? app.memory([...people.keys()], app.way), before = last?.before ?? new Set(app.owned), seen = new Set();
  const said = new Map([...Object.entries(last?.values ?? {}).map(([id, n]) => [Number(id), String(n)]), ...(last?.unsure ?? []).map(u => [u.id, `?${u.value}`])]);
  const handled = last?.handled ?? new Set(), cards = found.cards.filter(c => !handled.has(c.crop));
  const value = id => JSON.stringify([app.owned.has(id), app.stages.get(id), app.check.has(id)]);
  const corrected = new Set(last?.corrected);
  for (const [id, was] of last?.applied ?? []) if (value(id) !== was) corrected.add(id);
  app.way = "custom";
  app.scanned = true;
  for (const [key, n] of Object.entries(found.values)) {
    const id = Number(key);
    seen.add(id);
    if (corrected.has(id) || said.get(id) === String(n)) continue;
    app.owned.add(id);
    app.stages.set(id, n);
    app.check.delete(id);
  }
  for (const {id, value, crop} of found.unsure) {
    seen.add(id);
    if (corrected.has(id) || said.get(id) === `?${value}`) continue;
    app.owned.add(id);
    if (value !== null) app.stages.set(id, value);
    else if (!before.has(id)) app.stages.delete(id);
    app.check.add(id);
    if (crop) app.crops.set(id, crop); else app.crops.delete(id);
  }
  const missing = [...before].filter(id => !corrected.has(id) && !seen.has(id) && app.owned.has(id)), gone = found.complete ? missing : [];
  for (const id of gone) { app.owned.delete(id); app.check.delete(id); }
  // Everything was seen, but some cards could not be named: they may be exactly the missing ones.
  if (!found.complete && found.seen_all && found.filter === "off" && cards.length)
    for (const id of missing) { app.check.add(id); app.crops.delete(id); }
  app.touched();
  const applied = new Map(last?.applied);
  for (const id of people.keys()) applied.set(id, value(id));
  return {...found, cards, handled, before, applied, corrected, read: seen.size, fresh: [...seen].filter(id => !before.has(id)), gone, undo};
}

// The rows that are missing, drawn like the list in the game: the row above, the empty places, the row below.
// Row numbers are never shown, the game has none. over: nothing more comes, so the end of the list counts too.
const face = id => id === null ? h("span.nobody", {"aria-hidden": "true"}, "?") :
  h("span", {title: people.get(id).name}, portrait(id, 40), h("span.sr", people.get(id).name));
export function spots(s, over = false) {
  const columns = s.columns || Math.max(6, ...(s.near ?? []).map(n => Math.max(n.above?.length ?? 0, n.below?.length ?? 0, n.row?.length ?? 0)));
  const wide = el => { el.style.setProperty("--columns", columns); return el; };       // a style attribute is not allowed here
  const line = ids => h("div.line", (ids ?? []).map(face)), skip = off => off > 1 ? h("p.skip", {"aria-hidden": "true"}, "⋮") : null;
  return (s.near ?? []).filter(n => n.kind === "again" || n.below?.length || over || s.bottom).map(n => wide(h("li.spot", {class: n.kind},
    n.kind === "again" ? [line(n.row), h("p", T.scan.pause)] : [
      n.above?.length ? line(n.above) : h("p", T.scan.top), skip(n.above_off),
      h("div.miss", Array.from({length: columns * Math.min(n.count, 2)}, () => h("i")), h("b", n.count > 1 ? fmt(T.scan.missedRows, {n: n.count}) : T.scan.missedRow)),
      skip(n.below_off), n.below?.length ? line(n.below) : h("p", T.scan.bottom)])));
}

export function createScan(app) {
  let summary = null, live = null, taps = null;       // live: the open dialog and the scan that belongs to it
  const box = h("section.scanned", {hidden: true, "aria-labelledby": "scanned-title"});

  // ── the summary above the grid ──
  const names = ids => ids.length && ids.length <= 6 ? ids.map(id => people.get(id).name).join(COMMA) : "";
  function kept(s) {                        // why nobody was removed
    if (s.filter === "on") return T.scan.keptFilter;
    if (s.near?.some(n => n.kind === "gap")) return T.scan.keptRows;
    if (s.gaps.length) return fmt(T.scan.keptGaps, {rows: rowText(s.gaps)});
    if (s.seen_all && s.cards.length) return T.scan.keptCards;
    return s.seen_all ? T.scan.keptUnknown : s.kind === "pictures" ? T.scan.keptPictures : T.scan.keptEnd;
  }
  // Who is missing can also be tapped, as long as there are only a few to look through.
  function tapList() {
    const left = [...people.keys()].filter(id => !app.owned.has(id));
    if (!summary.near?.some(n => n.kind === "gap") || !left.length || left.length > 30) return null;
    return h("div.taps", h("p", T.scan.tap), h("div", left.map(id => h("button.tap", {type: "button", "data-tap": id,
      onclick: e => app.pick(id, e.currentTarget, e.detail > 0)}, portrait(id, 64), h("span.stage"), h("span.name", people.get(id).name)))));
  }
  function release() {                      // the reader need not wait any longer
    if (summary?.go_on) post("scan/cancel", {id: summary.go_on}).catch(() => {});
  }
  function draw() {
    box.hidden = !summary || app.way !== "custom";
    if (!summary) return box.replaceChildren();
    const s = summary, hide = () => { release(); summary = null; draw(); }, where = s.complete ? [] : spots(s, true);
    for (const b of taps?.querySelectorAll(".tap") ?? []) {
      const id = Number(b.dataset.tap), own = app.owned.has(id);
      b.setAttribute("aria-pressed", String(own));
      b.querySelector(".stage").textContent = own ? stageText(app.stageOf(id)) : "";
    }
    const line = (label, n, ids = []) => h("li", h("b", fmt(T.roster.people, {n})), label, names(ids) ? h("small", names(ids)) : null);
    const focus = box.contains(document.activeElement) && document.activeElement.id === "scanned-title";
    box.replaceChildren(
      h("header", h("h3#scanned-title", {tabindex: "-1"}, fmt(T.scan.read, {n: s.read})),
        h("button.quiet", {type: "button", "data-do": "undo", onclick: () => { s.undo(); hide(); toast(T.scan.undone); }}, T.scan.undo),
        h("button.quiet", {type: "button", "data-do": "close", onclick: hide}, T.scan.hide)),
      h("ul", line(T.scan.toCheck, app.check.size), line(T.scan.fresh, s.fresh.length, s.fresh), line(T.scan.gone, s.gone.length, s.gone)),
      ...[s.complete ? null : h("p.kept", icon("info"), kept(s)),
        where.length ? h("ul.spots", where) : null,
        s.go_on ? h("div.go-on", h("button.primary", {type: "button", "data-do": "go-on", onclick: () => game(s.go_on)}, T.scan.goOn), h("p", T.scan.goOnHelp)) : null,
        taps,
        s.unknown ? h("p", icon("info"), fmt(T.scan.unknown, {n: s.unknown})) : null,
        s.bad ? h("p", icon("alert"), fmt(T.scan.badPictures, {n: s.bad})) : null,
        s.cards.length ? h("div.cards", h("p", T.scan.cards), s.cards.map(card)) : null].filter(Boolean));
    if (focus) document.getElementById("scanned-title").focus({preventScroll: true});
  }
  function card(c) {
    const drop = () => {
      const at = summary.cards.indexOf(c);
      if (c.crop) summary.handled.add(c.crop);
      summary.cards.splice(at, 1);
      draw();
      const next = box.querySelectorAll(".cards .card")[at];
      (next?.querySelector("button") ?? box.querySelector("#scanned-title")).focus({preventScroll: true});
    };
    return h("div.card", c.crop ? h("img", {src: c.crop, alt: T.scan.crop}) : null,
      h("div", c.guesses.map(id => h("button.quiet.guess", {type: "button", "data-id": id, onclick: () => {
        if (c.value !== null) app.stages.set(id, c.value);
        else if (!app.owned.has(id)) app.stages.delete(id);
        if (c.crop) app.crops.set(id, c.crop);
        app.owned.add(id);
        app.check.add(id);
        app.touched();
        drop();
      }}, portrait(id, 40), people.get(id).name)), h("button.quiet", {type: "button", "data-do": "nobody", onclick: drop}, T.scan.nobody)));
  }

  // ── common to both dialogs ──
  const title = document.title;
  function open(kind, dialog, show, fail, on = false) {         // on: a later part of the scan in the summary
    const mine = live = {id: null, kind, latest: null, show, fail, dialog, on};
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (live !== mine) return;
      stop();
      live = null;
      document.title = title;
    });
    document.body.append(dialog);
    dialog.showModal();
  }
  function stop(keepalive = false) {        // forget this scan, whatever it found
    if (live?.id) leave(live, live.id, keepalive);
    if (live) live.id = null;
  }
  function leave(mine, id, keepalive) {     // a later part can be gone on with again
    if (mine.on && summary) summary.go_on = id;
    post("scan/cancel", {id, keep: mine.on}, keepalive).catch(() => {});
  }
  async function begin(request) {
    const mine = live;
    try {
      const {id} = await request;
      if (live !== mine) return leave(mine, id);       // closed before the answer came
      mine.id = id;
      if (mine.latest) update(mine.latest);
    } catch (err) {
      if (live !== mine) return;
      if (mine.on && err.status === 404) return mine.fresh();        // the reader is gone: from the beginning
      mine.fail(err.status === 409 ? T.scan.busy : err.code === "size" ? T.scan.tooLarge : err.code === "picture" ? T.scan.notPicture : T.scan.broken);
    }
  }
  async function update(state) {            // from the live updates of the server
    const mine = live;
    if (!mine) return;
    mine.latest = state;
    if (!state || state.id !== mine.id) return;
    if (state.phase === "running" || state.phase === "finishing") return mine.show(state);
    if (state.phase !== "done") { stop(); return mine.fail(T.scan.broken); }
    mine.id = null;
    let found;
    try { found = await post("scan/result", {id: state.id}); } catch { found = null; }
    if (live !== mine) return;
    if (!found) return mine.fail(T.scan.broken);
    if (!Object.keys(found.values).length && !found.unsure.length && !found.cards.length)
      return mine.fail(mine.kind === "pictures" ? T.scan.noList : T.scan.nothing);
    live = null;
    mine.dialog.close();
    if (!mine.on) release();
    const next = applyScan(app, found, mine.on ? summary : null);
    summary = {...next, kind: mine.kind};
    taps = tapList();
    draw();
    box.scrollIntoView();
    document.getElementById("scanned-title").focus({preventScroll: true});
    document.title = title;
    if (!document.hasFocus()) {             // the user is in the game: the taskbar tells that it is over
      document.title = `${T.scan.finished} · ${title}`;
      addEventListener("focus", () => { document.title = title; }, {once: true});
    }
  }
  addEventListener("pagehide", () => stop(true));

  // ── the game window ──
  function game(from = null) {              // from: the scan to go on with
    const count = h("strong"), ask = h("span.asks"), strip = h("div.list-rows", {"aria-hidden": "true"});
    const top = h("li", h("span.box", icon("check")), T.scan.top), bottom = h("li", h("span.box", icon("check")), T.scan.bottom);
    const why = h("p.why", {role: "status"});
    const end = h("button.primary", {type: "button", "data-do": "finish", onclick: () => {
      const id = live?.id;
      if (!id) return;
      end.disabled = true;
      post("scan/finish", {id}).catch(() => {
        if (live?.dialog !== dialog || live.id !== id) return;
        end.disabled = false;
        why.textContent = T.scan.broken;
        why.classList.add("bad");
      });
    }}, T.scan.finish);
    const again = h("button.primary", {type: "button", "data-do": "again", hidden: true, onclick: () => { dialog.close(); game(); }}, T.scan.again);
    const how = h("ol.how", {hidden: !!from}, [T.scan.how1, T.scan.how2, T.scan.how3].map(t => h("li", t))), help = h("p", {hidden: !from}, T.scan.goOnHelp);
    const places = h("ul.spots", {hidden: true});
    let drawn = "", held = [], since = 0, later;     // held: the missing rows on the screen
    const dialog = h("dialog.scan", {"aria-labelledby": "scan-title"}, h("h2#scan-title", T.scan.title), how, help,
      h("div.live", h("div.numbers", count, ask, h("ul.ends", top, bottom)), strip, why, places),
      h("p.safe", T.scan.safe),
      h("div.actions", h("button.quiet", {type: "button", "data-do": "cancel", onclick: () => dialog.close()}, T.scan.cancel), end, again));

    // While pictures wait to be read, a missing row may be among them: nothing is called missed. What stands there
    // already stays for a second, so that a short wait does not make it flicker.
    function hold(s) {
      const now = performance.now(), known = (s.near ?? []).map(n => JSON.stringify(n));
      clearTimeout(later);
      if (!s.reading) { since = 0; return s.near ?? []; }
      since ||= now;
      const left = 1000 - (now - since), rest = left > 0 ? held.filter(n => known.includes(JSON.stringify(n))) : [];
      if (rest.length) later = setTimeout(() => { if (live?.dialog === dialog) show(s); }, left + 1);
      return rest;
    }
    function reason(s) {
      if (s.phase === "finishing") return T.scan.finishing;
      if (s.code !== "ok") return T.scanReason[s.code];
      if (s.filter === "on") return T.scanReason.filter;
      if (s.behind) return T.scan.behind;
      if (!s.known && !s.ask) return s.hdr ? T.scanReason.hdr : T.scan.looking;
      if (s.rows === null) return T.scanReason.noBar;
      if (places.children.length) return T.scan.near;
      if (s.reading) return s.top && s.bottom ? T.scan.finishing : T.scan.ends;
      if (s.near) return s.top && s.bottom ? T.scan.holes : T.scan.ends;
      if (s.gaps.length) return fmt(T.scan.missing, {rows: rowText(s.gaps)});
      if (s.again.length) return fmt(T.scan.oneMore, {rows: rowText(s.again.map(r => [r, r]))});
      return s.top && s.bottom ? T.scan.holes : T.scan.ends;
    }
    function show(s) {
      count.textContent = fmt(T.scan.count, {n: s.known});
      ask.textContent = s.ask ? fmt(T.scan.asks, {n: s.ask}) : "";
      top.classList.toggle("yes", s.top);
      bottom.classList.toggle("yes", s.bottom);
      held = hold(s);
      const key = JSON.stringify([held, s.columns, s.bottom]);
      if (key !== drawn) places.replaceChildren(...spots({...s, near: held}));
      drawn = key;
      places.hidden = !places.children.length;
      const rows = s.rows ?? 0;
      if (strip.children.length !== rows) strip.replaceChildren(...Array.from({length: rows}, () => h("i")));
      [...strip.children].forEach((el, k) => el.classList.toggle("yes", !s.gaps.some(([a, b]) => k + 1 >= a && k + 1 <= b)));
      const code = s.phase === "finishing" ? "finishing" : s.code !== "ok" ? s.code : s.filter === "on" ? "filter" :
        s.hdr && !s.known && !s.ask ? "hdr" : "ok", text = reason(s);
      if (why.textContent !== text) why.textContent = text;
      dialog.dataset.code = code;
      why.classList.toggle("bad", !["ok", "finishing"].includes(code));
      end.disabled = s.phase === "finishing" || !(s.known || s.ask);
      document.title = `${fmt(T.scan.count, {n: s.known})} · ${title}`;
    }
    function fail(text) {
      clearTimeout(later);
      why.textContent = text;
      why.classList.add("bad");
      dialog.dataset.code = "stopped";
      end.hidden = true;
      again.hidden = false;
      document.title = title;
    }
    show({code: "ok", known: 0, ask: 0, rows: null, gaps: [], again: [], phase: "running", top: false, bottom: false});
    open("game", dialog, show, fail, !!from);
    live.fresh = () => {
      live.on = how.hidden = false;
      help.hidden = true;
      begin(post("scan/start", {window: WINDOW}));
    };
    begin(post("scan/start", {window: WINDOW, go_on: from}));
  }

  // ── picture files, for a PC where the window cannot be captured ──
  function pictures() {
    let files = [], reading = false;
    const input = h("input#pictures.sr", {type: "file", accept: KINDS.join(","), multiple: true, onchange: () => { add([...input.files]); input.value = ""; }});
    const count = h("strong"), message = h("p.why", {role: "status"});
    const clear = h("button.quiet", {type: "button", "data-do": "clear", onclick: () => { files = []; say(); }}, T.pictures.clear);
    const read = h("button.primary", {type: "button", "data-do": "read", onclick: () => {
      reading = true;
      say(T.pictures.sending, false);
      begin(send("scan/pictures", files));
    }}, T.pictures.read);
    const choose = h("label.quiet.choose-files", {for: "pictures"}, T.pictures.choose);
    const dialog = h("dialog.scan.pictures", {"aria-labelledby": "pictures-title"},
      h("h2#pictures-title", T.pictures.title), h("p", T.pictures.help),
      h("div.live", h("div.numbers", count, input, choose, clear), message), h("p.safe", T.pictures.safe),
      h("div.actions", h("button.quiet", {type: "button", "data-do": "cancel", onclick: () => dialog.close()}, T.scan.cancel), read));

    function say(text = "", bad = !!text) {
      count.textContent = fmt(T.pictures.count, {n: files.length});
      message.textContent = text;
      message.classList.toggle("bad", bad);
      clear.hidden = !files.length;
      input.disabled = clear.disabled = reading;
      choose.classList.toggle("off", reading);
      read.disabled = reading || !files.length;
    }
    function add(more) {
      if (reading) return;
      const good = more.filter(f => KINDS.includes(f.type) && f.size > 0), room = [];
      let size = files.reduce((n, f) => n + f.size, 0);
      for (const f of good) if (f.size <= BYTES && files.length + room.length < MOST && size + f.size <= ALL) {
        size += f.size;
        room.push(f);
      }
      files = [...files, ...room];
      say(good.length < more.length ? T.scan.notPicture : room.length < good.length ? T.scan.tooLarge : "");
    }
    dialog.addEventListener("paste", e => {
      const got = [...e.clipboardData.files];
      e.preventDefault();
      if (got.length) add(got); else if (!reading) say(T.pictures.noPaste);
    });
    say();
    open("pictures", dialog, s => say(s.total === 0 ? T.pictures.sending :
      fmt(T.pictures.reading, {n: Math.min((s.done ?? 0) + 1, s.total), max: s.total}), false),
      text => { reading = false; say(text); });
  }

  return {box, game, pictures, update, draw, clear() { release(); summary = null; draw(); }};
}
