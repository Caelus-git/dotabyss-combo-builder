// Step 2: choose a condition, read the party.
import {T, COMMA, lang, people, gearNames, gearPictures, nameOf, codeText, countdown, fmt, h, icon, itemPicture, portrait, stageText} from "./util.js";
import {pin} from "./pin.js";

const MODES = ["idle", "manual"], CRYSTALS = ["붕괴", "허공"], LENGTHS = [60, 120];
export const BOSSES = ["빙하", "기아", "천사", "연옥", "혜성"];
const CURES = ["boss_def_down", "boss_healer", "boss_charm", "boss_miltiu"];
const members = p => [...p.front, ...p.back, ...p.assist];
const crystalText = name => name ? T.crystal[name] ?? name : T.crystal.none;

function seat(lane, n, id, opts) {
  const label = fmt(T.board.seat, {lane: T.lane[lane], n: n + 1});
  if (!id) return h("li.seat.vacant", {"aria-label": `${label} ${T.board.vacant}`},
    h("span.pic", h("span.face.noface")), h("span.name", opts.ghost ? "" : T.board.vacant));
  const changed = opts.compare && !opts.compare.has(id);
  const value = opts.stages ? stageText(opts.stages[id] ?? 0) : null;
  return h("li.seat", {class: changed ? "changed" : ""},
    h("span.sr", label + (changed ? ` ${T.alt.changed}` : "") + (value ? ` ${value}` : "")),
    h("span.pic", portrait(id), lane === "back" ? h("span.no", {"aria-hidden": "true"}, n + 1) : null,
      value ? h("span.stage", {class: opts.stages[id] ? "" : "zero", "aria-hidden": "true"}, value) : null),
    h("span.name", nameOf(id)));
}

// The four rows are always there with the same size, also before a result exists.
export function lineup(party, crystal, opts = {}) {
  const p = party ?? {front: [], back: [], assist: [], crystal_back: crystal, crystal_front: null};
  const o = {...opts, ghost: !party};
  const row = (cls, title, help, gem, lane, from, count) => h("div.row", {class: cls},
    h("div.side", h("strong", title), help ? h("small", help) : null, gem),
    h("ol.seats", Array.from({length: count}, (_, k) => seat(lane, from + k, p[lane][from + k], o))));
  const gem = (name, big) => h("span.gem", {class: (big ? "big " : "") + ({붕괴: "collapse", 허공: "void"}[name] ?? (name ? "other" : "off"))},
    icon("gem"), h("span.sr", T.crystal.slot), crystalText(name));
  return h("div.lineup", {class: [party ? "" : "ghost", opts.compact ? "compact" : ""].join(" "), "aria-hidden": party ? undefined : "true"},
    row("front", T.board.front, null, party ? gem(p.crystal_front) : null, "front", 0, Math.max(1, party ? p.front.length : 1)),
    row("chain", T.board.chain, T.board.chainHelp, gem(p.crystal_back ?? crystal, true), "back", 0, 4),
    row("reserve", T.board.reserve, T.board.reserveHelp, null, "back", 4, party ? Math.max(1, p.back.length - 4) : 2),
    row("assist", T.board.assist, null, null, "assist", 0, 3));
}

// Who gets the mantle first. An order only, never an amount.
const mantle = ids => ids.length ? h("span.mantle", fmt(ids.length > 1 ? T.board.mantleOrder : T.board.mantleOne,
  {names: ids.map(nameOf).join(" → ")})) : null;

// `fold` names a list that opens, so that a new drawing can open the same ones again.
function gear(party, fold) {
  // Weapons have the numbers 1xxxxxxx. Nothing at all for the whole party: the calculator did not say.
  const said = Object.keys(party.gear).length > 0, bare = said ? members(party).filter(id =>
    !party.gear[id]?.some(g => Math.floor(g / 1e7) === 1 || !gearNames[g])) : [];
  if (!said) return party.mantle_order.length ? h("div.gear", mantle(party.mantle_order)) : null;
  // Every member in the order of the party, and every item alike, ticked or not (user, 2026-12-23). Weapon first.
  const item = g => h("dd", gearPictures[g] ? itemPicture(gearPictures[g]) : null,
    h("span", gearNames[g] ?? T.board.gearUnknown));
  return h("details.gear", {"data-fold": fold}, h("summary", T.board.gear, mantle(party.mantle_order)),
    bare.length ? h("p.line-note", fmt(T.board.noWeapon, {names: bare.map(nameOf).join(COMMA)})) : null,
    h("dl", members(party).map(id => h("div", h("dt", portrait(id), h("span", nameOf(id))),
      bare.includes(id) ? h("dd.bare", T.board.noWeaponShort) : null,
      [...party.gear[id] ?? []].sort((a, b) => a - b).map(item)))));
}

function note(kind, title, lines) {
  return h("div.note", {class: kind}, icon(kind === "warn" ? "alert" : "info"),
    h("div", h("strong", title), lines.map(t => h("p", t))));
}

function notes(card, party) {
  const inside = new Set(members(party));
  const list = [];
  const warn = card.warnings.filter(w => !w.id || inside.has(w.id));
  if (warn.length) list.push(note("warn", T.warnings.title, warn.map(w =>
    !w.id && !Object.hasOwn(T.warnings, w.code) ? T.warnings.generalNoName : codeText("warnings", w.code, {name: w.id ? nameOf(w.id) : ""}))));
  if (card.relaxed.length) list.push(note("info", T.relaxed.title,
    [...new Set(card.relaxed.map(c => codeText("relaxed", c))), T.relaxed.why]));
  return list;
}

// An empty seat of an assist is never the choice of the calculator: there is nobody else in the roster. Maybe somebody was forgotten there.
function fewAssists(app, party) {
  const n = [...app.owned].filter(id => people.get(id)?.lane === "assist").length;
  if (party.assist.length >= 3 || n >= 3) return null;
  return h("div.note.warn.few", icon("alert"), h("div", h("strong", n ? fmt(T.fewAssists.some, {n}) : T.fewAssists.none)),
    h("button.quiet", {type: "button", onclick: () => app.toLane("assist")}, T.fewAssists.go));
}

// Who leaves and who comes: two portraits with an arrow, as a sentence for a screen reader. `named`: with the names.
function difference(base, other, named) {
  const a = members(base), b = members(other);
  const out = a.filter(id => !b.includes(id)), inn = b.filter(id => !a.includes(id));
  if (!out.length && !inn.length) return named ? null : h("span.swap", JSON.stringify(a) === JSON.stringify(b) ? T.alt.same : T.alt.order);
  if (out.length !== inn.length) return null;
  const who = (id, side) => h("span.who", {class: side, title: nameOf(id)}, portrait(id), named ? h("span.name", nameOf(id)) : null);
  return h("div.pairs", {class: named ? "named" : ""},
    h("span.sr", out.map((id, k) => fmt(T.alt.swap, {out: nameOf(id), in: nameOf(inn[k])})).join(" · ")),
    out.map((id, k) => h("span.pair", {"aria-hidden": "true"}, who(id, "leaves"), h("i.arrow"), who(inn[k], "comes"))));
}

// How much less damage is expected: [short for the closed line, the whole sentence]. Never the damage itself.
function expected(loss) {
  if (typeof loss !== "number") return null;
  const n = Math.max(0, Math.round(loss));
  return n ? [`−${n}%`, fmt(T.alt.loss, {n})] : ["±0%", T.alt.lossNone];
}
// The same for a boss, where time and the chance to win count. The server has already taken out what must not be a number.
function against(d) {
  if (!d) return null;
  const n = Math.abs(d.value ?? 0), key = d.kind === "time" || d.kind === "win" ? `${d.kind}.${d.value > 0 ? "more" : "less"}` : d.kind;
  return [fmt(T.boss.short[key], {n}), fmt(T.boss.long[key], {n})];
}
const chip = say => {
  return say && h("span.chip", {title: say[1]}, h("span.sr", say[1]), h("span", {"aria-hidden": "true"}, say[0]));
};

// One line, closed at first: the name, who changes and what it costs. `rows`: [{party, say or loss_percent, leaves, by, also}], usually one. A healer has
// two groups of them, by `by`. `text`: the words of the tab. `also`: other reasons for the same party. `more`: a last sentence.
function alternative(kind, rows, card, text = k => T.alt[k], more = null) {
  const main = new Set(members(card.best)), groups = [...new Set(rows.map(row => row.by))].map(by => rows.filter(row => row.by === by));
  let k = 0;
  return h("details.alt", {class: kind, "data-fold": kind},
    h("summary", h("div.line-up", h("h4", [kind, ...new Set(rows.flatMap(row => row.also ?? []))].map(k => h("span.stamp", text(k)))),
      h("div.sets", groups.map(group => h("div.changes", group.map(row => h("div.change", difference(card.best, row.party), chip(row.say ?? expected(row.loss_percent))))))))),
    groups.map((group, n) => [groups.length > 1 ? h("h5.group", T.alt[`by.${group[0].by}`]) : null,
      h("p.first", n ? T.alt[`byHelp.${group[0].by}`] : text(kind + "Help")), group.map(({party, loss_percent, leaves, say = expected(loss_percent)}) => {
      // Codes name what the 1st place already said; here only what is new in this party.
      const extra = {...card, relaxed: [], warnings: card.warnings.filter(w => w.id && !main.has(w.id))};
      const out = T.alt[`leaves.${leaves}`];
      return h("section", say || out ? h(groups.length > 1 ? "h6.outcome" : "h5.outcome", out ? h("strong", out) : null, say ? h("span", say[1]) : null) : null,
        difference(card.best, party, true),
        lineup(party, card.best.crystal_back, {compare: main, compact: true, stages: card.stages}), notes(extra, party), gear(party, `${kind}/gear${k++}`));
    })]), more ? h("p.first.more", more) : null);
}

// Why there is no such party, closed too.
const without = (kind, title, text) => h("details.note.info", {"data-fold": kind},
  h("summary", icon("info"), h("strong", title)), h("p", text));

// What stands beside the first place, in the main tab.
function besides(card) {
  const list = [];
  if (card.tied) list.push(alternative("tied", [{party: card.tied}], card));
  if (card.position) list.push(alternative("position", [{party: card.position, loss_percent: card.position.loss_percent}], card));
  // Without a party: nothing, by design. The two fields for many small enemies are one line here.
  for (const [kind, fields] of [["def_down", ["def_down"]], ["mob", ["mob", "mob_all"]]]) {
    const rows = fields.map(f => card[f]).filter(row => row?.party);
    if (rows.length) list.push(alternative(kind, rows, card));
  }
  for (const kind of ["healer", "tank"]) {
    const row = card.survival?.[kind];
    if (row?.options.length) list.push(alternative(kind, row.options, card));
    else if (row) list.push(without(kind, T.alt[kind + "None"], codeText("survival", row.reason ?? "")));
  }
  if (card.dealer?.options.length) list.push(alternative("dealer", card.dealer.options, card));
  if (card.assault?.party) list.push(alternative("assault", [card.assault], card));
  else if (card.assault?.needed) list.push(without("assault", T.reason.title, codeText("reason", card.assault.reason ?? "")));
  return list;
}

// The same for a boss: first what helps against this one. A party for two reasons stands at the first of them and carries both names.
function besidesBoss(card) {
  const list = [], text = k => T.bossAlt[k] ?? T.alt[k];
  for (const kind of new Set(card.swaps.map(s => s.why[0]))) {
    const own = card.swaps.filter(s => s.why[0] === kind), rows = own.filter(s => s.party)
      .map(s => ({party: s.party, leaves: s.leaves, also: s.why.slice(1), say: against(s.difference)}));
    const twin = card.swaps.find(s => s.party && s.leaves && s.why.indexOf(kind) > 0);        // one of this kind stands above
    if (rows.length) list.push(alternative(kind, rows, card, text, twin && fmt(T.boss.above, {party: T.alt[`leaves.${twin.leaves}`], name: text(twin.why[0])})));
    else if (CURES.includes(kind) || ["healer", "tank"].includes(kind)) {
      const why = own[0].reason ?? "", code = `${kind}.${why}`;        // a sentence of this kind's own goes before the common one
      list.push(without(kind, text(code) ?? text(kind + "None"), codeText("bossReason", Object.hasOwn(T.bossReason, code) ? code : why)));
    }
  }
  if (card.tied) list.splice(list.findLastIndex(e => CURES.includes(e.dataset.fold)) + 1, 0, alternative("tied", [{party: card.tied}], card, text));
  return list;
}

// The two levels of the view: as they are shown, and as the server names them in a card (null: the mean).
const bossLevel = (app, v) => { const all = app.levels.boss_level[v.boss], n = v.boss_levels[v.boss]; return all.includes(n) ? n : app.levels.usual[v.boss]; };
const isStory = (app, v, n = bossLevel(app, v)) => n === app.levels.very_hard[v.boss];
const saidLevel = (app, v) => fmt(isStory(app, v) ? T.boss.level.storyShort : "{n}", {n: bossLevel(app, v)});
const ownLevel = (app, v) => app.levels.level.includes(v.level) ? v.level : null;
const asked = (app, v) => [bossLevel(app, v), ownLevel(app, v)];

// What was assumed for the choice, and what to know about the first place: one sentence each, no numbers.
// `text` with these parts in one piece: no line ends in the middle of "level 100, about 61 seconds".
const whole = (text, parts) => parts.reduce((list, part) => {
  const rest = list.pop(), at = rest.indexOf(part);
  return at < 0 ? [...list, rest] : [...list, rest.slice(0, at), h("span.whole", part), rest.slice(at + part.length)];
}, [text]);

// At most one line about the strength, above the party, and never that a boss cannot be beaten.
function strength(app, card, v) {
  const lower = bossLevel(app, v) > Math.min(...app.levels.boss_level[v.boss]) ? [T.boss.lower] : [];
  if (card.hard) return [note("warn", T.boss.hard, [[T.boss.hardHelp, ...lower].join(lang === "ja" ? "" : " ")])];
  if (card.raised) return [note(card.risk ? "warn" : "info", T.boss.raised, lower)];        // says what `risk` says, and why this party
  return card.risk ? [note("warn", card.risk === "all" ? T.boss.risk : fmt(T.boss.riskLow, {level: card.risk}), lower)] : [];
}

function bossNotes(card) {
  const list = [], names = ids => ids.map(nameOf).join(COMMA), times = card.times.map(({level, seconds}) => fmt(T.boss.timeAt, {level, n: seconds}));
  if (card.times.length) list.push(note("info", whole(fmt(T.boss.time, {list: times.join(" · ")}), times), [T.boss.timeHelp]));
  if (card.falls.length) list.push(note("warn", fmt(T.boss.falls, {names: names(card.falls)}), []));
  for (const n of card.notes) list.push(note("warn", codeText("bossNote", n.code, {names: names(n.ids)}), []));
  return list;
}

// Two pages of the same kind: the main cards (crystal and length) and those of the bosses (boss and crystal).
export function createResult(app, boss = false) {
  const view = () => app.view, page = boss ? "boss" : "result";
  const cardName = v => boss ? `boss-${v.boss}-${v.mode}-${v.crystal}` : `${v.mode}-${v.crystal}-${v.length}`;
  // A card of other levels is no card of this view: until the server has sent the right one, there is none.
  const cardOf = v => { const card = app.cards[cardName(v)]; return card && boss && String(card.levels) !== String(asked(app, v)) ? undefined : card; };
  const modes = h("div.segments.modes", {role: "group", "aria-label": T.mode.label}, MODES.map(m =>
    h("button", {type: "button", "data-mode": m, onclick: () => app.look({mode: m})}, T.mode[m])));

  const levels = boss ? [["boss", n => app.look({boss_levels: {...view().boss_levels, [view().boss]: n}})], ["own", n => app.look({level: n})]].map(([kind, set]) =>
    h("label.level", h("span", T.boss.level[kind]), h("select", {"data-level-of": kind, onchange: e => set(Number(e.target.value) || null)}))) : [];
  const LOW = 90, levelHelp = h("p");        // characters below this level seldom have the abilities and the gear that are taken for granted
  const levelBox = boss ? h("div.boss-levels", levels, levelHelp) : null;
  function updateLevels(v) {
    const [here, own] = levels.map(l => l.lastChild), all = app.levels.boss_level[v.boss];
    if (here.dataset.boss !== v.boss) {
      here.dataset.boss = v.boss;
      here.replaceChildren(...all.map(n => h("option", {value: n}, fmt(isStory(app, v, n) ? T.boss.level.story : T.boss.level.option, {n}))));
    }
    if (!own.children.length) own.replaceChildren(h("option", {value: ""}, T.boss.level.mean), ...app.levels.level.map(n => h("option", {value: n}, n)));
    here.value = bossLevel(app, v);
    own.value = ownLevel(app, v) ?? "";
    levelHelp.textContent = [T.boss.level.help, ...((ownLevel(app, v) ?? LOW) < LOW ? [T.boss.level.helpLow] : [])].join(lang === "ja" ? "" : " ");
  }

  const cells = new Map();              // name -> {cell, part}: the part of the view that it chooses
  const matrix = h("div.matrix", {role: "group", "aria-label": T.matrix.label});
  const newCell = (part, name) => {
    const cell = h("button.cell", {type: "button", onclick: () => app.look(part)}, h("b.when", boss && part.crystal ? icon("gem") : null, name), h("span.state"),
      part.boss ? null : h("span.minis", {"aria-hidden": "true"}), h("span.bar", h("i")));
    cells.set(Object.values(part).join("-"), {cell, part});
    return cell;
  };
  const lock = () => h("div.locked", h("span", T.matrix.locked), h("button.quiet", {type: "button", onclick: () => app.unlockVoid(true)}, T.matrix.unlock));
  const bosses = boss ? h("div.bosses", {role: "group", "aria-label": T.boss.label}, BOSSES.map(b => newCell({boss: b}, T.boss.names[b]))) : null;
  for (const c of CRYSTALS) {
    const row = h("div.line", {class: c === "붕괴" ? "collapse" : "void", "data-crystal": c},
      h("span.gem", {class: c === "붕괴" ? "collapse" : "void"}, icon("gem"), T.crystal[c]));
    if (boss) row.firstChild.remove();
    row.append(...(boss ? [newCell({crystal: c}, T.crystal[c])] : LENGTHS.map(n => newCell({crystal: c, length: n}, T.length[n]))), lock());
    matrix.append(row);
  }

  const workText = h("span", {role: "status"}), workButton = h("button.quiet", {type: "button"});
  const work = h("div.work", workText, workButton);
  const main = h("section.board", {"aria-live": "off"}), alts = h("section.alts");
  const live = h("p.sr", {role: "status"});
  const basis = h("span.basis"), basisLine = h("p"), bondLine = h("p.bond", {hidden: true});
  const bare = h("div.bare-gear", {hidden: true}, h("span.basis", T.basis.noGear),
    h("button.quiet", {type: "button", onclick: () => app.toGear()}, T.basis.pickGear));
  // Nobody said a breakthrough: this must be seen before the parties, not below them.
  const blank = h("div.blank", {hidden: true}, h("p", icon("info"), T.basis.noneHelp),
    h("button.quiet", {type: "button", onclick: () => app.scan()}, T.scan.start));
  const box = h("div.pick", {class: boss ? "of-boss" : ""}, bosses, h("div.top", modes, basis, bare, work), blank, levelBox ?? h("p.length-help", T.length.help), matrix), slot = h("div.choose", box);
  const el = h(`section#page-${page}`,
    h(`h2.sr#${page}-title`, {tabindex: "-1"}, T.nav[page]),
    slot,
    h("div.pages", main, alts),
    h("footer.criteria", h("p", T.basis.score), basisLine, bondLine), live);
  const top = pin(el, slot, box, main);
  // Small, the button is only there for a screen reader. Whoever tabs to it is taken to where it can be seen.
  for (const part of [work, levelBox]) part?.addEventListener("focusin", e => { if (top.pinned() && e.target.matches(":focus-visible")) scrollTo(0, 0); });

  function updateMatrix() {
    const v = view();
    if (boss) updateLevels(v);
    for (const b of modes.children) b.setAttribute("aria-pressed", String(b.dataset.mode === v.mode));
    for (const row of matrix.children) row.classList.toggle("is-locked", row.dataset.crystal === "허공" && !app.voidUnlocked);
    for (const {cell, part} of cells.values()) {
      const card = cardOf({...v, ...part}), now = Object.entries(part).every(([k, value]) => v[k] === value);
      const state = !card ? "waiting" : card.state === "waiting" && app.paused ? "paused" : card.state;
      cell.setAttribute("aria-pressed", String(now));
      const label = app.owned.size ? T.matrix[state] : "";
      if (cell.dataset.state !== state || cell.dataset.label !== label) {
        cell.dataset.state = state;
        cell.dataset.label = label;
        cell.querySelector(".state").textContent = label;
      }
      cell.querySelector(".bar i").style.transform = `scaleX(${state === "running" ? Math.max(.03, card.progress ?? 0) : 0})`;
      const key = card?.state === "done" ? card.best.back.slice(0, 4).join() : "";
      const minis = cell.querySelector(".minis");
      if (minis && minis.dataset.key !== key) {
        minis.dataset.key = key;
        minis.replaceChildren(...(key ? card.best.back.slice(0, 4).map(id => portrait(id, 28)) : []));
      }
    }
    const all = Object.entries(app.cards).filter(([name]) => boss ? name.startsWith(`boss-${v.boss}-`) : !name.startsWith("boss-")).map(([, c]) => c);
    const open = Boolean(app.busy) || Object.entries(app.cards).some(([name, c]) => {
      const [kind, which] = name.split("-");
      return c.state === "waiting" || c.state === "running" || c.again ||
        kind === "boss" && String(c.levels) !== String(asked(app, {...v, boss: which}));
    });
    work.hidden = !all.length;
    // The buttons only show the cards of this mode. Without the name of the running one the page looks as if it stood still.
    const now = app.busy, other = now && now !== cardName(v);
    const going = other ? fmt(app.slow ? T.work.otherSlow : T.work.other, {card: said(now)}) : app.slow ? T.work.slow : T.work.running;
    workText.textContent = app.paused && open ? T.work.paused : open ? going :
      all.every(c => c.state === "done" && c.saved) ? T.work.done : T.work.partial;
    workButton.hidden = !open;
    workButton.textContent = app.paused ? T.work.resume : T.work.stop;
    workButton.onclick = () => app.paused ? app.plan() : app.stop();
    top.changed([workText.textContent, open, all.length > 0, app.voidUnlocked, basis.textContent, bare.hidden, levelHelp.textContent].join());
  }

  // The bar and the remaining time change in place, without a new drawing.
  const clock = countdown();
  let timed = "", fed = null;
  function updateMeter(name, card, state) {
    const bar = main.querySelector(".progress"), running = state === "running";
    if (timed !== name || !running) clock.reset();
    timed = name;
    if (!bar) return;
    const share = running ? card.progress ?? 0 : 0, text = main.querySelector(".left");
    bar.firstChild.style.transform = `scaleX(${running ? Math.max(.02, share) : 0})`;
    bar.setAttribute("aria-valuenow", Math.round(share * 100));
    if (!running) text.textContent = "";
    else if (card !== fed || !text.textContent) text.textContent = clock.feed(card.seconds_left);
    fed = card;
    if (text.textContent) bar.setAttribute("aria-valuetext", text.textContent); else bar.removeAttribute("aria-valuetext");
  }

  let drawn = "";
  const opened = new Set();                 // what is open, by name, as long as the same card is looked at
  function updateBoard() {
    const v = view(), card = cardOf(v);
    const state = !card ? "waiting" : card.state === "waiting" && app.paused ? "paused" : card.state;
    redraw(v, card, state);
    updateMeter(cardName(v), card, state);
  }

  function redraw(v, card, state) {
    const {progress, seconds_left, saved, ...rest} = card ?? {};
    const key = JSON.stringify([v, state, rest, app.owned.size]);
    if (key === drawn) return;
    const before = drawn && JSON.parse(drawn);
    drawn = key;
    for (const d of el.querySelectorAll("details")) opened[d.open ? "add" : "delete"](d.dataset.fold);
    const other = before && JSON.stringify(before[0]) !== JSON.stringify(v);
    const focus = el.contains(document.activeElement) && document.activeElement.closest("summary")?.parentNode.dataset.fold;
    if (other) opened.clear();
    if (other) top.place(() => draw(v, card, state)); else draw(v, card, state);
    for (const d of el.querySelectorAll("details")) {
      d.open = opened.has(d.dataset.fold);
      if (focus && d.dataset.fold === focus) d.firstChild.focus({preventScroll: true});
    }
    if (before && before[1] !== state) live.textContent = `${title(v)} ${T.matrix[state]}`;
  }
  // The name of a card for the reader. The other page's cards have one too.
  function said(name) {
    const parts = name.split("-");
    const [names, mode, crystal, length] = parts[0] === "boss" ? [T.boss.names[parts[1]], ...parts.slice(2)] : [null, ...parts];
    return [names, T.mode[mode], T.crystal[crystal], T.length[length]].filter(Boolean).join(" · ");
  }
  const title = v => said(cardName(v));

  // Only that the other crystal is stronger, never by how much. The button is gone after the click: its focus goes to the choice.
  const better = crystal => h("p.better", h("span", fmt(T.board.better, {crystal: T.crystal[crystal]})),
    h("button.quiet", {type: "button", onclick: () => {
      app.look({crystal});
      cells.get(boss ? crystal : `${crystal}-${view().length}`)?.cell.focus({preventScroll: true});
    }}, fmt(T.board.betterGo, {crystal: T.crystal[crystal]})));

  // Where a few presses by hand help an idle player most. A boss that needs them has the way to its manual party too.
  const tip = v => h("div.tip", icon("info"), h("p", T.boss.tip[v.boss] ?? T.boss.tip.usual), T.boss.tip[v.boss] ? h("button.quiet", {type: "button", onclick: () => {
    app.look({mode: "manual"});
    modes.querySelector("[data-mode=manual]").focus({preventScroll: true});
  }}, T.boss.tipGo) : null);

  function draw(v, card, state) {
    main.dataset.state = state;
    main.dataset.crystal = v.crystal;
    const basis = v.mode === "idle" ? T.basis.idle : !boss ? T.basis[`manual-${v.crystal}`] : T.boss.manualOwn[v.boss] ?? T.boss.manual[v.crystal];
    const stamp = {done: T.board.first, running: T.board.searching, waiting: T.board.waiting, paused: T.matrix.paused,
      impossible: T.matrix.impossible, error: T.matrix.error}[state];
    const head = h("header.board-head", h("div", h("h3", title(v)), h("p", basis), boss ? [h("p.assumed", ...whole(fmt(T.boss.level.card, {boss: saidLevel(app, v), own: ownLevel(app, v) ?? T.boss.level.mean}), [saidLevel(app, v), String(ownLevel(app, v) ?? T.boss.level.mean)])), h("p", T.boss.assumed[v.boss]), card?.assumed.worn || !["done", "impossible", "error"].includes(state) ? h("p", {class: card?.assumed.worn ? "" : "unsaid", "aria-hidden": card?.assumed.worn ? undefined : "true"}, T.boss.worn) : null, h("p", T.boss.uncounted)] : null), h("span.stamp", {class: state}, stamp),
      card?.better_crystal && state === "done" ? better(card.better_crystal) : h("div.meter", h("div.progress", {role: "progressbar", "aria-label": T.matrix.progress, "aria-valuemin": "0", "aria-valuemax": "100",
        "aria-hidden": state === "running" ? undefined : "true"}, h("i")), h("span.left")));
    if (!app.owned.size) {
      main.replaceChildren(h("div.message-page", h("h3", T.emptyRoster.title), h("p", T.emptyRoster.help),
        h("button.primary.scan-first", {type: "button", onclick: () => app.scan()}, T.scan.start),
        h("button.quiet", {type: "button", onclick: () => app.go("roster")}, T.emptyRoster.go)));
      alts.replaceChildren();
      alts.hidden = true;
      return;
    }
    alts.hidden = state === "impossible" || state === "error";
    if (state === "impossible") return main.replaceChildren(head, impossible(card));
    if (state === "error") {
      const known = card.reason && Object.hasOwn(T.error, card.reason) && !["title", "retry", "general"].includes(card.reason);
      return main.replaceChildren(head, h("div.message-page", h("h3", T.error.title), h("p", known ? T.error[card.reason] : T.error.general),
        h("button.primary", {type: "button", onclick: () => app.retry(cardName(v))}, T.error.retry)));
    }
    const party = card?.best ?? null, done = state === "done";
    const line = done ? null : party ? T.board.interim : {running: T.board.empty, waiting: T.board.queued, paused: T.board.pausedHelp}[state];
    main.replaceChildren(head, ...(boss && done ? strength(app, card, v) : []), ...(boss && v.mode === "idle" ? [tip(v)] : []), lineup(party, v.crystal, {stages: card?.stages}), ...[party && fewAssists(app, party)].filter(Boolean), ...(done ? [...(boss ? bossNotes(card) : []), ...notes(card, party), gear(party, "gear")].filter(Boolean) : [h("p.wait", line)]));
    const list = !done ? [] : boss ? besidesBoss(card) : besides(card);
    alts.replaceChildren(h("h3", T.alt.title), ...(list.some(e => e.querySelector(".chip")) ? [h("p.legend", boss ? T.boss.lossHelp : T.alt.lossHelp)] : []),
      ...(list.length ? list : [h("p.quiet-page", done ? T.alt.none : T.alt.searching)]));
  }

  function impossible(card) {
    const items = Object.entries(card.shortage ?? {}).filter(([k, n]) => T.lane[k] && n > 0)
      .map(([k, n]) => fmt(T.impossible.item, {lane: T.lane[k], n}));
    return h("div.message-page", h("h3", T.impossible.title),
      h("p.strong", items.length ? fmt(T.impossible.short, {list: items.join(COMMA)}) : T.impossible.general),
      h("p", T.impossible.rule),
      h("button.primary", {type: "button", onclick: () => app.go("roster")}, T.impossible.edit));
  }

  return {el, update() {
    const none = app.owned.size > 0 && app.blank();
    const [name, help] = none ? [T.basis.none, T.basis.noneHelp] : app.way === "custom" ? [T.basis.custom, T.basis.customHelp] : [T.basis.breakthrough, T.basis.breakthroughHelp];
    basis.textContent = name;
    basis.title = help;
    basisLine.textContent = `${name} · ${help}`;
    basisLine.hidden = none;
    const bond = cardOf(view())?.assumed.bond;          // only what the calculation of this card says of itself
    bondLine.hidden = !bond;
    bondLine.textContent = bond ? fmt(T.basis.bond, {n: bond}) : "";
    blank.hidden = !none;
    bare.hidden = !app.owned.size || app.gear.size > 0;
    updateMatrix();
    updateBoard();
  }};
}
