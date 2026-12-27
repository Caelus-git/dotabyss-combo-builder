// The choice of a card stays reachable further down: the same elements, small, below the tabs.
// `slot` keeps the full height in the page and only the box inside it is taken out. So nothing on the page moves when
// it changes, and where it changes depends on the scroll position alone: no flicker at the border.

let owner;                          // whose page is shown: two of them have such a part
const GAP = 12;                     // between the pinned part and the title of a party

export function pin(el, slot, box, after) {
  let edge = 0, on = false, drawn = "";          // edge: the lower side of the small box in the window. 0: does not fit
  const root = document.documentElement;
  const small = yes => {
    box.classList.toggle("pinned", yes);
    slot.style.height = yes ? slot.dataset.height : "";
  };

  function measure() {
    if (!el.isConnected) return;
    small(false);
    const full = slot.getBoundingClientRect().height;
    if (!full) {                                  // the other page is shown
      edge = 0; on = false;
      el.style.minHeight = "";
      if (owner === el) root.style.scrollPaddingTop = "";
      return;
    }
    owner = el;
    slot.dataset.height = `${full}px`;
    small(true);
    edge = box.getBoundingClientRect().bottom;
    if (edge > innerHeight / 3) edge = 0;
    small(on = false);
    root.style.scrollPaddingTop = `${(edge || tabs()) + GAP}px`;     // the focus never goes behind it
    follow();
  }

  // The tabs alone, when the window is too low for more.
  const tabs = () => document.querySelector(".bar").getBoundingClientRect().height;

  function follow() {
    const want = edge > 0 && slot.getBoundingClientRect().bottom <= edge;
    if (want !== on) small(on = want);
    // The room that place() added goes as soon as the page can do without it.
    if (el.style.minHeight && scrollY <= root.scrollHeight - innerHeight - spare()) el.style.minHeight = "";
  }
  const spare = () => {
    const bottom = Math.max(...[...el.children].map(e => e.getBoundingClientRect().bottom));
    return Math.max(0, el.getBoundingClientRect().bottom - bottom);
  };

  // `change` draws another card. Whoever reads a party gets the title of the new one at the same place.
  function place(change) {
    const line = edge || (el.isConnected ? tabs() : 0), down = el.isConnected && after.getBoundingClientRect().top < line;
    change();
    if (!down) return;
    const to = scrollY + after.getBoundingClientRect().top - line - GAP;
    const missing = Math.ceil(to - (root.scrollHeight - innerHeight));
    if (missing > 0) el.style.minHeight = `${el.getBoundingClientRect().height + missing}px`;     // a short page could not scroll so far
    scrollTo({top: to, behavior: "instant"});
    follow();
  }

  addEventListener("scroll", follow, {passive: true});
  addEventListener("resize", measure);
  new ResizeObserver(() => { if (!on || !slot.getBoundingClientRect().height) measure(); }).observe(slot);
  return {place, pinned: () => on, changed(key) { if (key !== drawn) { drawn = key; if (on) measure(); } }};
}
