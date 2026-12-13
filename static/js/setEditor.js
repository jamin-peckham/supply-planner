// Set editor: a standard set laid out like the trip board, one card per category with
// its supplies and how many a trip needs. Lighter than the trip board: no claims,
// states, filters, meals or notes. Every change saves at once; removals can be undone.
// Rows are keyed "supplyId|categoryId" (a supply appears once per card).
import { editEntity, removeEntity } from './actions.js';
import { api } from './api.js';
import { dropsAfter, initMasonry, itemSlot, renderBoard } from './board.js';
import { showContextMenu } from './contextMenu.js';
import { dropZone, mark } from './dnd.js';
import { helpHtml, helpOpen, helpToggleHtml, showHelpPage, toggleHelp, turnHelpPage } from './help.js';
import { confirmDialog, editSet, editTrip, formModal } from './modals.js';
import { canSeeSupply, store, supplyByName, visibleItems, visibleSupplies } from './store.js';
import { esc, toast } from './ui.js';

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const keyOf = (r) => `${r.supply_id}|${r.category_id}`;
const refOf = (key) => {
  const [supply_id, category_id] = key.split('|');
  return { supply_id, category_id };
};
const board = () => document.getElementById('board');

/** The rows someone sees: everything except other people's own (personal) supplies. */
export const visibleRows = (sset) =>
  sset.supplies.filter((r) => {
    const s = store.maps.supplies.get(r.supply_id);
    return !s || canSeeSupply(s);
  });

const rowByKey = (key) => store.set?.supplies.find((r) => keyOf(r) === key) ?? null;

// Reorder mode shows drag grips, for touch screens where HTML5 drag doesn't work.
let reordering = false;
let reorderingSetId = null;
export const setReordering = () => reordering;
const GRIP = '<span class="grip" data-grip data-act="grip" title="Drag to reorder" aria-hidden="true"><i class="bi bi-grip-vertical"></i></span>';

// --- Rendering -----------------------------------------------------------------

function headerHtml(sset) {
  const rows = visibleRows(sset);
  const summary = sset.category_ids.length
    ? `${plural(rows.length, 'supply', 'supplies')} on ${plural(sset.category_ids.length, 'card')}.`
    : 'Empty so far.';
  return `<header class="trip-header set-header">
    <div class="d-flex align-items-start gap-2 flex-wrap">
      <div class="me-auto">
        <div class="set-kicker"><i class="bi bi-collection"></i> Standard set</div>
        <h1 class="h3 mb-0 trip-title">${esc(sset.display_name)}</h1>
        ${sset.description ? `<div class="text-body-secondary small">${esc(sset.description)}</div>` : ''}
      </div>
      ${helpToggleHtml()}
      <button type="button" class="btn btn-sm btn-outline-secondary" data-act="set-edit" title="Rename or describe the set" aria-label="Edit set name and description"><i class="bi bi-pencil"></i></button>
      <button type="button" class="btn btn-sm btn-primary" data-act="set-apply"><i class="bi bi-box-arrow-in-down-right"></i> Apply to trip…</button>
      <button type="button" class="btn btn-sm btn-outline-secondary" data-act="set-menu" title="More" aria-label="More set actions"><i class="bi bi-three-dots"></i></button>
    </div>
    <p class="small text-body-secondary mt-2 mb-0">${summary} Apply it to a trip to add them; anything the trip already has is skipped.</p>
    ${helpHtml()}
  </header>`;
}

function countHtml(row, name, supply) {
  if (supply?.per_person) {
    return '<span class="item-count is-met" title="One per trip member (set on the library supply)"><i class="bi bi-people"></i>each</span>';
  }
  return `<span class="set-stepper" role="group" aria-label="How many of ${esc(name)}">
    <button type="button" class="btn btn-icon" data-act="set-dec" title="One fewer" aria-label="One fewer ${esc(name)}"${row.count <= 1 ? ' disabled' : ''}><i class="bi bi-dash"></i></button>
    <button type="button" class="set-count-btn" data-act="set-count" title="Change how many" aria-label="${row.count} ${esc(name)}, change how many">×${row.count}</button>
    <button type="button" class="btn btn-icon" data-act="set-inc" title="One more" aria-label="One more ${esc(name)}"><i class="bi bi-plus"></i></button>
  </span>`;
}

function rowHtml(row) {
  const supply = store.maps.supplies.get(row.supply_id);
  const name = supply?.display_name ?? '(deleted supply)';
  const lock = supply?.personal_to
    ? '<i class="bi bi-lock-fill item-personal" title="Your own supply: nobody else sees it here. Applying the set adds it only to trips you\'re on." aria-label="Just for you"></i>'
    : '';
  return `<li class="item set-item" draggable="true" data-drag-type="setrow" data-drag-id="${esc(keyOf(row))}" data-drag-name="${esc(name)}">
    ${GRIP}
    <span class="item-name" title="${esc(supply?.notes || name)}">${lock}${esc(name)}</span>
    ${countHtml(row, name, supply)}
    <button type="button" class="btn btn-icon" data-act="set-remove-item" title="Remove from set" aria-label="Remove ${esc(name)} from set"><i class="bi bi-x-lg"></i></button>
  </li>`;
}

/** Autocomplete for a card: library supplies that default to this category and aren't on the card yet. */
function supplyOptions(sset, categoryId) {
  const onCard = new Set(sset.supplies.filter((r) => r.category_id === categoryId).map((r) => r.supply_id));
  return visibleSupplies()
    .filter((s) => !s.archived && s.default_category_id === categoryId && !onCard.has(s.id))
    .map((s) => `<option value="${esc(s.display_name)}"></option>`)
    .join('');
}

function cardHtml(sset, categoryId) {
  const rows = visibleRows(sset).filter((r) => r.category_id === categoryId);
  const name = store.name('categories', categoryId);
  const body = rows.length ? rows.map(rowHtml).join('') : '<li class="item-empty">Empty card: drop supplies here</li>';
  return `<article class="card cat-card set-card" data-category-id="${categoryId}">
    <div class="card-header" draggable="true" data-drag-type="setcard" data-drag-id="${categoryId}" data-drag-name="${esc(name)}" data-drag-preview=".cat-card" title="Drag to reorder">
      ${GRIP}
      <span class="cat-name">${esc(name)}</span>
      <span class="cat-progress" title="Supplies on this card">${rows.length}</span>
      <button type="button" class="btn btn-icon" data-act="set-cat-menu" title="More" aria-label="More actions for ${esc(name)}"><i class="bi bi-three-dots"></i></button>
      <button type="button" class="btn btn-icon" data-act="set-remove-cat" title="Remove from set" aria-label="Remove ${esc(name)} from set"><i class="bi bi-x-lg"></i></button>
    </div>
    <ul class="items">${body}</ul>
    <form class="quick-add" data-act="set-quick-add" data-focus-key="setcat-${categoryId}">
      <input class="form-control form-control-sm" list="setSupplyOptions-${categoryId}" placeholder="Add supply…" aria-label="Add supply to ${esc(name)}">
      <datalist id="setSupplyOptions-${categoryId}">${supplyOptions(sset, categoryId)}</datalist>
    </form>
  </article>`;
}

export function setEditorHtml(sset) {
  if (reorderingSetId !== sset.id) {
    reordering = false;
    reorderingSetId = sset.id;
  }
  return `${headerHtml(sset)}
    <div class="board-grid">${sset.category_ids.map((c) => cardHtml(sset, c)).join('')}
      <div class="add-card" data-act="set-add-category" role="button" tabindex="0">
        <i class="bi bi-plus-lg"></i><span>Add category</span>
        <small>or drag categories and supplies here from the library</small>
      </div>
    </div>
    <div class="board-footer">
      ${reordering ? '<button type="button" class="btn btn-primary reorder-done" data-act="set-end-reorder"><i class="bi bi-check2"></i><span>Done</span></button>' : ''}
    </div>`;
}

/** After the editor's HTML is in place: layout and drop zones. */
export function mountSetEditor(root) {
  root.classList.toggle('is-reordering', reordering);
  initMasonry(root.querySelector('.board-grid'));
  root.querySelectorAll('.set-card').forEach(cardDropZone);
}

// --- Changes -------------------------------------------------------------------

/** Run a change on the open set and show the set it returns. */
async function setCall(method, path, body) {
  const sset = store.set;
  if (!sset) return null;
  const updated = await api[method](`/standard-sets/${sset.id}${path}`, body);
  store.setSet(updated);
  return updated;
}

/** Remove something, then offer Undo, which puts the set's rows and cards back as they were. */
async function removeWithUndo(method, path, body, message) {
  const before = store.set;
  if (!before) return;
  await setCall(method, path, body);
  toast(message, 'secondary', {
    action: {
      label: 'Undo',
      run: async () => store.setSet(await api.patch(`/standard-sets/${before.id}`, { supplies: before.supplies, category_ids: before.category_ids })),
    },
  });
}

/**
 * Add a library object to the open set: a supply (to `categoryId`, else its default
 * category's card, in front of `before`) or a category card.
 */
export async function addToSet(type, id, { categoryId, before } = {}) {
  if (type === 'category') {
    if (store.set.category_ids.includes(id)) return toast(`${store.name('categories', id)} is already on this set.`, 'secondary');
    await setCall('post', '/categories', { category_id: id });
    return toast(`Added the ${store.name('categories', id)} card.`, 'success');
  }
  if (type !== 'supply') return toast('Only categories and supplies go into a standard set.', 'warning');
  const was = new Map(store.set.supplies.map((r) => [keyOf(r), r.count]));
  const updated = await setCall('post', '/supplies', { supply_id: id, category_id: categoryId ?? null, before: before ?? null, viewer_id: store.currentUserId });
  if (updated) announce(was, updated);
}

/** One toast for an add: the new row, or the raised count. */
function announce(was, updated) {
  const row = updated.supplies.find((r) => was.get(keyOf(r)) !== r.count);
  if (!row) return;
  const name = store.name('supplies', row.supply_id);
  toast(
    was.has(keyOf(row)) ? `${name}: now ${row.count} in this set.` : `Added ${name} to ${store.name('categories', row.category_id)}.`,
    'success',
  );
}

async function quickAdd(form) {
  const input = form.querySelector('input');
  const name = input.value.trim();
  if (!name) return;
  const categoryId = form.closest('.set-card').dataset.categoryId;
  const match = supplyByName(name);
  input.value = '';
  const was = new Map(store.set.supplies.map((r) => [keyOf(r), r.count]));
  const body = match ? { supply_id: match.id } : { new_name: name };
  const updated = await setCall('post', '/supplies', { ...body, category_id: categoryId, viewer_id: store.currentUserId });
  if (!match) await store.loadAll(); // a new name also made a library supply
  if (updated) announce(was, updated);
  board().querySelector(`.set-card[data-category-id="${categoryId}"] .quick-add input`)?.focus();
}

const setCount = (row, count) => setCall('put', '/supplies/count', { supply_id: row.supply_id, category_id: row.category_id, count });

async function askCount(row) {
  await formModal({
    title: 'How many does a trip need?',
    submitLabel: 'Save',
    fields: [{ name: 'count', label: store.name('supplies', row.supply_id), type: 'number', min: 1, value: row.count, required: true }],
    onSubmit: (v) => setCount(row, Math.max(1, v.count || 1)),
  });
}

function removeRows(rows) {
  const message = rows.length === 1 ? `Removed ${store.name('supplies', rows[0].supply_id)} from the set.` : `Removed ${plural(rows.length, 'supply', 'supplies')} from the set.`;
  return removeWithUndo('post', '/supplies/remove', { entries: rows.map((r) => ({ supply_id: r.supply_id, category_id: r.category_id })) }, message);
}

async function removeCard(categoryId) {
  const n = visibleRows(store.set).filter((r) => r.category_id === categoryId).length;
  const name = store.name('categories', categoryId);
  if (n && !(await confirmDialog(`Remove “${name}” and its ${plural(n, 'supply', 'supplies')} from this set?`))) return;
  await removeWithUndo('del', `/categories/${categoryId}`, undefined, `Removed the ${name} card${n ? ` and ${plural(n, 'supply', 'supplies')}` : ''}.`);
}

async function addCategoryPrompt() {
  const onSet = new Set(store.set.category_ids);
  const options = store.categories.filter((c) => !onSet.has(c.id)).map((c) => ({ value: c.id, label: c.display_name }));
  await formModal({
    title: 'Add category',
    submitLabel: 'Add',
    fields: [
      ...(options.length ? [{ name: 'category_id', label: 'Existing category', type: 'select', options: [{ value: '', label: '—' }, ...options] }] : []),
      { name: 'new_name', label: options.length ? '…or a new category' : 'New category', placeholder: 'e.g. First aid' },
    ],
    onSubmit: async (v) => {
      await setCall('post', '/categories', v.category_id ? { category_id: v.category_id } : { new_name: v.new_name });
      if (!v.category_id) await store.loadAll();
      return true;
    },
  });
}

async function moveRowPrompt(row) {
  const others = store.categories.filter((c) => c.id !== row.category_id).map((c) => ({ value: c.id, label: c.display_name }));
  await formModal({
    title: `Move ${store.name('supplies', row.supply_id)}`,
    submitLabel: 'Move',
    fields: [{ name: 'category_id', label: 'To card', type: 'select', options: others, help: 'A card that already has it adds the counts together.' }],
    onSubmit: (v) => setCall('post', '/supplies/move', { entries: [refOf(keyOf(row))], category_id: v.category_id }),
  });
}

/** Merge the set into a trip, then offer to open that trip. */
async function applyToTrip() {
  const sset = store.set;
  if (!store.trips.length) return startTrip();
  const result = await formModal({
    title: `Apply “${sset.display_name}”`,
    submitLabel: 'Apply',
    fields: [
      {
        name: 'trip_id',
        label: 'Trip',
        type: 'select',
        options: store.trips.map((t) => ({ value: t.id, label: t.display_name })),
        value: store.trips[0].id,
        help: 'Adds the set’s cards and supplies. Supplies the trip already has on that card are skipped.',
      },
    ],
    onSubmit: async (v) => {
      const before = store.maps.trips.get(v.trip_id);
      const after = await api.post(`/trips/${v.trip_id}/apply-set/${sset.id}`);
      return { before, after };
    },
  });
  if (!result) return;
  const { before, after } = result;
  await store.loadAll();
  const added = visibleItems(after).length - (before ? visibleItems(before).length : 0);
  toast(`Applied “${sset.display_name}” to ${after.display_name}: ${added ? `added ${plural(added, 'item')}` : 'nothing new to add'}.`, 'success', {
    action: { label: 'Open trip', run: () => store.openTrip(after.id) },
  });
}

/** Create a trip and fill it from this set. */
async function startTrip() {
  const sset = store.set;
  const created = await editTrip(null);
  if (!created) return;
  const trip = await api.post(`/trips/${created.id}/apply-set/${sset.id}`);
  await store.loadAll();
  store.openTrip(trip.id);
  toast(`Started ${trip.display_name} from “${sset.display_name}”.`, 'success');
}

function toggleReorder(on = !reordering) {
  reordering = on;
  renderBoard();
}

// --- Menus ---------------------------------------------------------------------

function setMenu(anchor) {
  const sset = store.set;
  showContextMenu(anchor, [
    { label: 'Edit name and description…', icon: 'bi-pencil', action: () => editSet(sset).then((s) => s && store.setSet(s)) },
    { label: 'Apply to trip…', icon: 'bi-box-arrow-in-down-right', action: applyToTrip },
    { label: 'Start a new trip from this set…', icon: 'bi-signpost-split', action: startTrip },
    { label: reordering ? 'Done reordering' : 'Reorder', icon: 'bi-arrow-down-up', action: () => toggleReorder() },
    { label: 'Close set', icon: 'bi-x-circle', action: () => store.openSet(null) },
    'divider',
    { label: 'Delete set…', icon: 'bi-trash', danger: true, action: () => removeEntity('set', sset.id) },
  ]);
}

function cardMenu(e, categoryId) {
  showContextMenu(e, [
    { label: 'Rename / edit category…', icon: 'bi-pencil', action: () => editEntity('category', categoryId) },
    { label: reordering ? 'Done reordering' : 'Reorder', icon: 'bi-arrow-down-up', action: () => toggleReorder() },
    'divider',
    { label: 'Remove from set', icon: 'bi-trash', danger: true, action: () => removeCard(categoryId) },
  ]);
}

function rowMenu(e, row) {
  const supply = store.maps.supplies.get(row.supply_id);
  showContextMenu(e, [
    { label: 'Change how many…', icon: 'bi-123', disabled: !!supply?.per_person, action: () => askCount(row) },
    { label: 'Move to card…', icon: 'bi-arrow-left-right', action: () => moveRowPrompt(row) },
    { label: 'Edit library supply…', icon: 'bi-backpack', action: () => editEntity('supply', row.supply_id) },
    'divider',
    { label: 'Remove from set', icon: 'bi-trash', danger: true, action: () => removeRows([row]) },
  ]);
}

// --- Drag and drop -------------------------------------------------------------

function cardDropZone(card) {
  const categoryId = card.dataset.categoryId;
  const moving = (p) => (p.type === 'setrow' ? [p.id] : []);
  dropZone(card, {
    accepts: (p) => ['supply', 'setrow', 'setcard'].includes(p.type),
    onOver: (p, e) => {
      if (p.type === 'setcard') return mark(card, dropsAfter(card, e.clientX) ? 'drop-after' : 'drop-before');
      const before = itemSlot(card, e.clientY, moving(p));
      mark(before ?? card.querySelector('.items'), before ? 'drop-before' : 'drop-end');
    },
    onDrop: (p, e) => {
      if (p.type === 'setcard') {
        const order = store.set.category_ids;
        const before = dropsAfter(card, e.clientX) ? order[order.indexOf(categoryId) + 1] : categoryId;
        if (p.id === before) return;
        return setCall('post', '/categories/move', { category_id: p.id, before_id: before ?? null });
      }
      const beforeKey = itemSlot(card, e.clientY, moving(p))?.dataset.dragId;
      const before = beforeKey ? refOf(beforeKey) : null;
      if (p.type === 'supply') return addToSet('supply', p.id, { categoryId, before });
      return setCall('post', '/supplies/move', { entries: [refOf(p.id)], category_id: categoryId, before });
    },
  });
}

// --- Events (board.js routes them here while a set is open) ----------------------

export function handleSetClick(e) {
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const rowEl = el.closest('.set-item');
  const row = rowEl ? rowByKey(rowEl.dataset.dragId) : null;
  const cardEl = el.closest('.set-card');
  switch (el.dataset.act) {
    case 'help-toggle':
      toggleHelp();
      if (helpOpen()) showHelpPage('Standard sets');
      renderBoard();
      return board().querySelector('[data-act="help-toggle"]')?.focus();
    case 'help-page':
      turnHelpPage(Number(el.dataset.step));
      return renderBoard();
    case 'set-edit':
      return editSet(store.set).then((s) => s && store.setSet(s));
    case 'set-apply':
      return applyToTrip();
    case 'set-menu':
      return setMenu(el);
    case 'set-end-reorder':
      return toggleReorder(false);
    case 'set-add-category':
      return addCategoryPrompt();
    case 'set-cat-menu':
      return cardMenu(el, cardEl.dataset.categoryId);
    case 'set-remove-cat':
      return removeCard(cardEl.dataset.categoryId);
    case 'set-inc':
      return row && setCount(row, row.count + 1);
    case 'set-dec':
      return row && row.count > 1 && setCount(row, row.count - 1);
    case 'set-count':
      return row && askCount(row);
    case 'set-remove-item':
      return row && removeRows([row]);
  }
}

export function handleSetSubmit(form) {
  if (form.matches('.quick-add')) return quickAdd(form);
}

export function handleSetKey(e) {
  if (e.key === 'Enter' && e.target.matches('.add-card')) {
    addCategoryPrompt();
    return true;
  }
  return false;
}

/** Escape leaves reorder mode. Returns whether it did anything. */
export function handleSetEscape() {
  if (!reordering) return false;
  toggleReorder(false);
  return true;
}

export function handleSetContextMenu(e) {
  const rowEl = e.target.closest('.set-item');
  if (rowEl) {
    const row = rowByKey(rowEl.dataset.dragId);
    if (row) rowMenu(e, row);
    return;
  }
  const cardEl = e.target.closest('.set-card');
  if (cardEl) return cardMenu(e, cardEl.dataset.categoryId);
  if (e.target.closest('.set-header')) return setMenu(e);
}
