// Library sidebar: a menu with one section per object type. Opening a section takes over
// the whole sidebar, with a back button on top; supplies are listed under their default
// category in the Categories & Supplies section.
// [+] on a section header creates; [+] on an entry adds it to the open trip;
// right-click opens the entry menu; entries can be dragged onto the board.
import { addToTrip, createEntity, editEntity, entityMenu } from './actions.js';
import { showContextMenu } from './contextMenu.js';
import { makeDraggable } from './dnd.js';
import { markRestocked, restockEntriesHtml, restockList, restockReason, restockText } from './restock.js';
import { visibleRows } from './setEditor.js';
import { store, UNCATEGORIZED_ID, visibleItems, visibleSupplies } from './store.js';
import { esc, storage } from './ui.js';

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function formatDates(t) {
  if (!t.start_date && !t.end_date) return `${plural(visibleItems(t).length, 'item')}`;
  return [t.start_date, t.end_date].filter(Boolean).join(' → ');
}

const SECTIONS = [
  {
    type: 'trip',
    title: 'Trips',
    icon: 'bi-signpost-split',
    list: (s) => s.trips,
    subtitle: (t) => formatDates(t),
    addIcon: 'bi-box-arrow-in-right',
    addTitle: 'Open trip',
  },
  {
    type: 'user',
    title: 'Users',
    icon: 'bi-people',
    list: (s) => s.users,
    subtitle: (u) => u.email,
    addTitle: 'Add to trip as member',
  },
  {
    // Supplies flagged as running low or whose stock expires soon (see restock.js).
    type: 'restock',
    title: 'Restock',
    icon: 'bi-arrow-repeat',
    list: () => restockList(),
    render: restockEntriesHtml,
    noCreate: true,
    empty: 'Nothing to restock. Right-click a supply and pick Running low, or give it an expiry date.',
  },
  {
    // Categories with their supplies nested under each supply's default category.
    type: 'category',
    title: 'Categories & Supplies',
    icon: 'bi-tags',
    list: (s) => s.categories,
    count: () => visibleSupplies().filter((x) => !x.archived).length,
    countTitle: 'Supplies',
    tree: true,
    create: [
      { type: 'category', label: 'New category', icon: 'bi-tags' },
      { type: 'supply', label: 'New supply', icon: 'bi-backpack' },
    ],
    addTitle: () => (store.set ? 'Add category card to set' : 'Add category card to trip'),
  },
  {
    // Reusable meals with their ingredients, for the trip's meal planner.
    type: 'meal',
    title: 'Meals',
    icon: 'bi-egg-fried',
    list: (s) => s.meals,
    subtitle: (m) =>
      m.ingredients.length
        ? m.ingredients.map((x) => x.name).join(', ')
        : 'No ingredients yet',
    addTitle: 'Add to a day of the trip',
  },
  {
    type: 'set',
    title: 'Standard Sets',
    icon: 'bi-collection',
    list: (s) => s.sets,
    subtitle: (x) => `${plural(visibleRows(x).length, 'supply', 'supplies')} · ${plural(x.category_ids.length, 'category', 'categories')}`,
    // With no trip open there's nothing to apply a set to, so + opens it in the set editor.
    addTitle: () => (store.trip ? 'Apply set to trip' : 'Edit set'),
    addIcon: () => (store.trip ? 'bi-plus-lg' : 'bi-pencil-square'),
  },
];

const SUPPLY_ENTRY = {
  type: 'supply',
  subtitle: (x) => [x.default_count > 1 && `×${x.default_count}`, restockReason(x) && restockText(x)].filter(Boolean).join(' · '),
  addTitle: () => (store.set ? 'Add to set (default category)' : 'Add to trip (default category)'),
};

let openSection = null; // type of the section filling the sidebar; null shows the menu
const collapsedCats = new Set(storage.get('sidebarCollapsedCategories', []));
const filters = {};

// Ids of library objects the open trip (or set) already uses, so the sidebar can grey
// them out. Entries stay usable: a supply can sit on more than one card.
let inTrip = { user: new Set(), category: new Set(), supply: new Set(), meal: new Set() };

function computeInTrip(trip) {
  if (store.set) {
    return {
      category: new Set(store.set.category_ids),
      supply: new Set(visibleRows(store.set).map((r) => r.supply_id)),
    };
  }
  return {
    user: new Set(trip?.member_ids ?? []),
    category: new Set(trip?.category_ids ?? []),
    supply: new Set((trip ? visibleItems(trip) : []).map((i) => i.supply_id)),
    meal: new Set((trip?.meals ?? []).map((m) => m.meal_id).filter(Boolean)),
  };
}

function entryHtml(section, obj, sub = section.subtitle(obj), tag = 'li') {
  const s = store;
  const active = (section.type === 'trip' && s.trip?.id === obj.id) || (section.type === 'set' && s.set?.id === obj.id);
  const me = section.type === 'user' && s.currentUserId === obj.id;
  const used = !!inTrip[section.type]?.has(obj.id);
  const where = s.set ? 'set' : 'trip';
  const addTitle = typeof section.addTitle === 'function' ? section.addTitle() : section.addTitle;
  const addIcon = (typeof section.addIcon === 'function' ? section.addIcon() : section.addIcon) || 'bi-plus-lg';
  return `<${tag} class="lib-entry${active ? ' active' : ''}${used ? ' in-trip' : ''}" tabindex="0" draggable="true"
      data-drag-type="${section.type}" data-drag-id="${obj.id}" data-drag-name="${esc(obj.display_name)}"${used ? ` title="${section.type === 'supply' ? `Already in this ${where}. Add it again to raise the count.` : `Already in this ${where}`}"` : ''}>
    <div class="lib-entry-text">
      <span class="lib-entry-name">${esc(obj.display_name)}${me ? ' <i class="bi bi-person-check text-primary" title="You"></i>' : ''}${
        obj.personal_to ? ' <i class="bi bi-lock-fill item-personal" title="Just for you: nobody else sees this supply" aria-label="Just for you"></i>' : ''
      }</span>
      ${sub ? `<small class="lib-entry-sub">${esc(sub)}</small>` : ''}
    </div>
    <button type="button" class="btn btn-icon" data-act="add" title="${esc(addTitle)}" aria-label="${esc(addTitle)}">
      <i class="bi ${addIcon}"></i></button>
  </${tag}>`;
}

// One group per category: the category entry, then its supplies. A filter matching
// the category shows all its supplies; otherwise only matching supplies are shown.
function treeHtml(section, q) {
  const groups = new Map(store.categories.map((c) => [c.id, []]));
  for (const sup of visibleSupplies()) {
    if (sup.archived) continue;
    (groups.get(sup.default_category_id) ?? groups.get(UNCATEGORIZED_ID))?.push(sup);
  }
  const matches = (o) => o.display_name.toLowerCase().includes(q);
  return store.categories
    .map((cat) => {
      const all = groups.get(cat.id);
      const supplies = !q || matches(cat) ? all : all.filter(matches);
      if (q && !supplies.length && !matches(cat)) return '';
      const open = !!q || !collapsedCats.has(cat.id);
      return `<li class="lib-group" data-category-id="${cat.id}">
        <div class="lib-cat-row">
          <button type="button" class="btn btn-icon lib-cat-toggle" data-act="toggle-cat" aria-expanded="${open}"
            aria-label="${open ? 'Collapse' : 'Expand'} ${esc(cat.display_name)}"${all.length ? '' : ' disabled'}>
            <i class="bi bi-chevron-right lib-chevron"></i></button>
          ${entryHtml(section, cat, `${plural(all.length, 'supply', 'supplies')}${cat.builtin ? ' · built-in' : ''}`, 'div')}
        </div>
        ${open && supplies.length ? `<ul class="lib-sublist">${supplies.map((x) => entryHtml(SUPPLY_ENTRY, x)).join('')}</ul>` : ''}
      </li>`;
    })
    .join('');
}

function renderList(section) {
  const ul = document.querySelector(`[data-section="${section.type}"] .lib-list`);
  const q = (filters[section.type] || '').trim().toLowerCase();
  let html;
  if (section.render) {
    html = section.render(q);
  } else if (section.tree) {
    html = treeHtml(section, q);
  } else {
    const items = section.list(store).filter((o) => !q || o.display_name.toLowerCase().includes(q));
    html = items.map((o) => entryHtml(section, o)).join('');
  }
  ul.innerHTML = html || `<li class="lib-empty">${q ? 'No matches' : section.empty ?? 'Nothing yet — use + to create one'}</li>`;
  ul.closest('[data-section]').querySelector('.lib-count').textContent = (section.count ?? ((s) => section.list(s).length))(store);
}

function renderUserPicker() {
  const sel = document.getElementById('currentUser');
  sel.innerHTML =
    `<option value="">— pick yourself —</option>` +
    store.users.map((u) => `<option value="${u.id}"${u.id === store.currentUserId ? ' selected' : ''}>${esc(u.display_name)}</option>`).join('');
}

export function renderSidebar() {
  inTrip = computeInTrip(store.trip);
  renderUserPicker();
  SECTIONS.forEach(renderList);
}

function initCollapseToggle() {
  const btn = document.getElementById('sidebarToggle');
  const sync = () => {
    const collapsed = document.documentElement.classList.contains('sidebar-collapsed');
    btn.innerHTML = `<i class="bi ${collapsed ? 'bi-chevron-double-right' : 'bi-chevron-double-left'}"></i>`;
    btn.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
    btn.setAttribute('aria-label', btn.title);
    btn.setAttribute('aria-expanded', String(!collapsed));
  };
  btn.addEventListener('click', () => {
    storage.set('sidebarCollapsed', document.documentElement.classList.toggle('sidebar-collapsed'));
    sync();
  });
  sync();
}

const WIDTH = { min: 240, max: 640, initial: 300 }; // px; CSS also caps it at half the window

/** Resize by dragging the right edge, or with the arrow keys on it; double-click resets. */
function initResizer() {
  const handle = document.getElementById('sidebarResizer');
  const sidebar = document.getElementById('sidebar');
  const limit = () => Math.max(WIDTH.min, Math.min(WIDTH.max, Math.floor(innerWidth / 2)));
  let width = storage.get('sidebarWidth') || WIDTH.initial;
  const apply = (px) => {
    width = Math.round(Math.max(WIDTH.min, Math.min(limit(), px)));
    document.documentElement.style.setProperty('--sp-sidebar-width', `${width}px`);
    handle.setAttribute('aria-valuenow', width);
  };
  const save = () => storage.set('sidebarWidth', width);
  handle.setAttribute('aria-valuemin', WIDTH.min);
  handle.setAttribute('aria-valuemax', WIDTH.max);
  handle.setAttribute('aria-valuenow', width);

  let grab = null; // distance from the pointer to the sidebar's edge while dragging
  // Otherwise the browser can start dragging a library entry next to the handle instead.
  handle.addEventListener('mousedown', (e) => e.preventDefault());
  handle.addEventListener('pointerdown', (e) => {
    if (!e.isPrimary || e.button !== 0) return;
    grab = sidebar.getBoundingClientRect().right - e.clientX;
    handle.setPointerCapture(e.pointerId);
    document.body.classList.add('sidebar-resizing');
  });
  handle.addEventListener('pointermove', (e) => {
    if (grab !== null) apply(e.clientX + grab);
  });
  handle.addEventListener('lostpointercapture', () => {
    grab = null;
    document.body.classList.remove('sidebar-resizing');
    save();
  });
  handle.addEventListener('dblclick', () => {
    apply(WIDTH.initial);
    save();
  });
  handle.addEventListener('keydown', (e) => {
    const step = { ArrowLeft: -20, ArrowRight: 20 }[e.key];
    if (!step) return;
    e.preventDefault();
    apply(sidebar.offsetWidth + step);
    save();
  });
}

/** Fill the sidebar with one section, or go back to the menu (null). Remembered in this browser. */
function showSection(type) {
  openSection = SECTIONS.some((s) => s.type === type) ? type : null;
  storage.set('sidebarSection', openSection);
  document.getElementById('sidebar').classList.toggle('in-section', !!openSection);
  document.querySelectorAll('#library [data-section]').forEach((el) => {
    const open = el.dataset.section === openSection;
    el.classList.toggle('is-open', open);
    el.querySelector('.lib-body').hidden = !open;
  });
}

/** Navigate on a click, keeping keyboard focus on something visible. */
function navigate(type) {
  const from = openSection;
  showSection(type);
  const targets = type
    ? document.querySelectorAll('[data-lib-back]') // one for desktop, one for the mobile header
    : document.querySelectorAll(`[data-section="${from}"] .lib-open`);
  [...targets].find((el) => el.offsetParent)?.focus();
}

export function initSidebar() {
  initCollapseToggle();
  initResizer();
  const root = document.getElementById('library');
  root.innerHTML = SECTIONS.map(
    (s) => `<section class="lib-section" data-section="${s.type}">
      <div class="lib-header">
        <button type="button" class="lib-open" data-act="open">
          <i class="bi ${s.icon}"></i>
          <span>${s.title}</span><span class="badge rounded-pill text-bg-secondary lib-count"${s.countTitle ? ` title="${s.countTitle}"` : ''}>0</span>
          <i class="bi bi-chevron-right lib-chevron ms-auto"></i>
        </button>
        <h2 class="lib-title"><i class="bi ${s.icon}"></i> ${s.title}</h2>
        ${s.noCreate ? '' : `<button type="button" class="btn btn-icon" data-act="create" title="${s.create ? 'New…' : `New ${s.title.replace(/s$/, '').toLowerCase()}`}" aria-label="Create">
          <i class="bi bi-plus-lg"></i></button>`}
      </div>
      <div class="lib-body" hidden>
        <input type="search" class="form-control form-control-sm lib-filter" placeholder="Filter ${s.title.toLowerCase()}…" aria-label="Filter ${s.title}">
        <ul class="lib-list"></ul>
      </div>
    </section>`,
  ).join('');
  showSection(storage.get('sidebarSection'));
  document.querySelectorAll('[data-lib-back]').forEach((btn) => btn.addEventListener('click', () => navigate(null)));

  root.addEventListener('click', (e) => {
    const sectionEl = e.target.closest('[data-section]');
    if (!sectionEl) return;
    const type = sectionEl.dataset.section;
    const section = SECTIONS.find((s) => s.type === type);
    const actEl = e.target.closest('[data-act]');
    const act = actEl?.dataset.act;
    if (act === 'open') {
      navigate(type);
    } else if (act === 'create') {
      if (section.create) {
        showContextMenu(actEl, section.create.map((c) => ({ ...c, action: () => createEntity(c.type) })));
      } else {
        createEntity(type);
      }
    } else if (act === 'toggle-cat') {
      const id = actEl.closest('.lib-group').dataset.categoryId;
      if (collapsedCats.has(id)) collapsedCats.delete(id);
      else collapsedCats.add(id);
      storage.set('sidebarCollapsedCategories', [...collapsedCats]);
      renderList(section);
    } else if (act === 'restocked') {
      const supply = store.maps.supplies.get(actEl.closest('.lib-entry').dataset.dragId);
      if (supply) markRestocked(supply);
    } else if (act === 'add') {
      const entry = actEl.closest('.lib-entry');
      addToTrip(entry.dataset.dragType, entry.dataset.dragId);
    }
  });
  root.addEventListener('dblclick', (e) => {
    const entry = e.target.closest('.lib-entry');
    if (entry && !e.target.closest('[data-act]')) editEntity(entry.dataset.dragType, entry.dataset.dragId);
  });
  root.addEventListener('keydown', (e) => {
    const entry = e.target.closest('.lib-entry');
    if (entry && e.key === 'Enter' && e.target === entry) addToTrip(entry.dataset.dragType, entry.dataset.dragId);
  });
  root.addEventListener('contextmenu', (e) => {
    const entry = e.target.closest('.lib-entry');
    if (!entry) return;
    showContextMenu(e, entityMenu(entry.dataset.dragType, entry.dataset.dragId));
  });
  root.addEventListener('input', (e) => {
    if (!e.target.classList.contains('lib-filter')) return;
    const type = e.target.closest('[data-section]').dataset.section;
    filters[type] = e.target.value;
    renderList(SECTIONS.find((s) => s.type === type));
  });
  makeDraggable(root);

  document.getElementById('currentUser').addEventListener('change', (e) => store.setCurrentUser(e.target.value));
}
