// Help panel inside the trip (or set editor) header: collapsed by default, opened with the ? button.
// Pages sit between full-height previous/next arrows. To add a page, append an entry to
// PAGES: { title, html }. Open/closed and the current page last for the browser session.
import { esc, session } from './ui.js';

// A non-interactive copy of a board chip, so the legend matches the real colors.
const chip = (cls, text = 'A', extra = '') => `<span class="chip ${cls} is-sample" aria-hidden="true">${text}${extra}</span>`;

const PAGES = [
  {
    title: 'Item states',
    html: `<ol class="help-states">
        <li><span class="help-swatch"><span class="item-count is-short" aria-hidden="true">0/1</span>${chip('chip-slot')}</span>
          <span><strong>Unclaimed</strong><br>nobody's bringing it</span></li>
        <li><span class="help-swatch">${chip('chip-needed')}</span>
          <span><strong>To get</strong><br>claimed, not got yet</span></li>
        <li><span class="help-swatch">${chip('chip-owned')}</span>
          <span><strong>Have</strong><br>got it, not packed</span></li>
        <li><span class="help-swatch">${chip('chip-packed', 'A', '<i class="bi bi-check-lg"></i>')}</span>
          <span><strong>Packed</strong><br>all packed = crossed out</span></li>
      </ol>
      <p class="help-foot">Tap a chip to move it to the next state. Blue ring = you. The filter buttons narrow by state, and hide cards with nothing left.</p>`,
  },
  {
    title: 'Just for me',
    html: `<p class="mb-2"><i class="bi bi-lock-fill"></i> <strong>Personal items</strong> are only on your list: nobody else sees them,
        and they don't count toward the group's progress.</p>
      <p class="mb-2">Turn <strong>Mine</strong> on and anything you add goes on your own list.
        Or pick <em>Just for me</em> on an item's menu, or <em>Just me</em> on a selection.</p>
      <p class="mb-2">Library supplies can be yours too: right-click one and pick <em>Just for me</em>.
        Only you see it in the library, and adding it to a trip always makes it your own item.</p>
      <p class="help-foot">Pick yourself under “I am” first. <em>Share with the group</em> puts an item back on the shared list.</p>`,
  },
  {
    title: 'Card menu',
    html: `<p class="mb-2"><i class="bi bi-three-dots"></i> The <strong>…</strong> button on a category card (or right-click it)
        packs everything on the card, marks it all as <em>Have</em>, renames the category or removes it.</p>
      <p class="mb-2"><i class="bi bi-arrows-collapse"></i> <strong>Collapse</strong> a card you're done with to just its header;
        <i class="bi bi-chevron-down"></i> opens it again.</p>
      <p class="help-foot">Collapsed cards are remembered in this browser, for each trip.</p>`,
  },
  {
    title: 'Trip notes',
    html: `<p class="mb-2"><i class="bi bi-journal-text"></i> The <strong>Notes</strong> tab is for anything the group should know:
        addresses, check-in times, gate codes, who's driving. Everyone on the trip sees and can edit them.</p>
      <p class="mb-2"><i class="bi bi-pin-angle-fill"></i> <strong>Pin</strong> a note to keep it at the top. Links are clickable.</p>
      <p class="help-foot">Ctrl+Enter adds or saves a note; Esc cancels an edit.</p>`,
  },
  {
    title: 'Restocking',
    html: `<p class="mb-2"><i class="bi bi-arrow-repeat restock-flag"></i> Used something up? Right-click the item (or the library supply)
        and pick <strong>Running low</strong>. It goes on the <strong>Restock</strong> list in the library.</p>
      <p class="mb-2"><i class="bi bi-hourglass-split restock-flag restock-expiring"></i> For things that go bad, set
        <em>Stock expires on</em> in the supply editor. It shows up 30 days ahead, and is flagged on any trip that ends after it.</p>
      <p class="help-foot">Bought more? Press <i class="bi bi-check2-circle"></i> on the Restock list, or pick <em>Restocked…</em> on its menu.</p>`,
  },
  {
    title: 'Standard sets',
    html: `<p class="mb-2"><i class="bi bi-collection"></i> A <strong>standard set</strong> is a reusable bundle of cards and supplies,
        like “Car camping basics”. Open one from <em>Standard Sets</em> in the library (double-click, or right-click and <em>Edit set</em>).</p>
      <p class="mb-2">The set editor works like a trip board: add supplies by typing on a card or dragging them from the library,
        use <i class="bi bi-dash"></i> / <i class="bi bi-plus"></i> for how many, drag rows and cards to reorder.</p>
      <p class="mb-2"><strong>Apply to trip…</strong> adds the set's cards and supplies to a trip, skipping what's already there.
        Or drag the set onto an open trip.</p>
      <p class="help-foot">Your own supplies in a set are only added to trips you're on. Save a trip as a set from its <strong>…</strong> menu.</p>`,
  },
];

let open = session.get('helpOpen', false) === true;
let page = Math.min(Math.max(0, Number(session.get('helpPage', 0)) || 0), PAGES.length - 1);

export const helpOpen = () => open;

export function toggleHelp() {
  open = !open;
  session.set('helpOpen', open);
}

/** Step to the previous (-1) or next (+1) page, wrapping around at either end. */
export function turnHelpPage(step) {
  page = (page + step + PAGES.length) % PAGES.length;
  session.set('helpPage', page);
}

export function helpToggleHtml() {
  return `<button type="button" class="btn btn-sm btn-outline-secondary${open ? ' active' : ''}" data-act="help-toggle"
    aria-expanded="${open}" aria-controls="tripHelp" title="${open ? 'Hide help' : 'Help'}" aria-label="${open ? 'Hide help' : 'Show help'}"><i class="bi bi-question-lg"></i></button>`;
}

/** Jump to the page with this title (e.g. the set editor opens help on its own page). */
export function showHelpPage(title) {
  const i = PAGES.findIndex((p) => p.title === title);
  if (i < 0) return;
  page = i;
  session.set('helpPage', page);
}

export function helpHtml() {
  const p = PAGES[page];
  const n = PAGES.length;
  const one = n < 2 ? ' disabled' : '';
  const label = (i) => `${PAGES[(i + n) % n].title} (page ${((i + n) % n) + 1} of ${n})`;
  const arrow = (dir, icon, text, i) =>
    `<button type="button" class="help-nav help-${dir}" data-act="help-page" data-step="${dir === 'prev' ? -1 : 1}"${one}
      aria-label="${esc(`${text} help page: ${label(i)}`)}" title="${esc(text)}"><i class="bi ${icon}"></i></button>`;
  return `<section class="trip-help" id="tripHelp" aria-roledescription="carousel" aria-label="Help"${open ? '' : ' hidden'}>
    ${arrow('prev', 'bi-chevron-left', 'Previous', page - 1)}
    <div class="help-page" role="group" aria-roledescription="slide" aria-label="${esc(label(page))}" aria-live="polite">
      <h2 class="help-title">${esc(p.title)}${n > 1 ? ` <span class="help-count">${page + 1}/${n}</span>` : ''}</h2>
      ${p.html}
    </div>
    ${arrow('next', 'bi-chevron-right', 'Next', page + 1)}
  </section>`;
}
