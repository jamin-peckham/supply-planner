// Meal planner: the trip's days, each with breakfast, lunch and dinner slots holding
// meals. A meal's ingredients are ordinary trip items (with meal_id set), so they get
// the same chips, claiming, selection and bulk actions as items on category cards.
import { addToTrip, editEntity, tripCall } from './actions.js';
import { api } from './api.js';
import { itemHtml, matchesFilter } from './board.js';
import { showContextMenu } from './contextMenu.js';
import { dropZone } from './dnd.js';
import { chooseMeal, confirmDialog, formModal, pickMealSlot } from './modals.js';
import { isPacked, MEAL_SLOTS, mealDayCount, mealDayLabel, store, tripDateDays } from './store.js';
import { esc, toast } from './ui.js';

const ingredientsOf = (trip, mealId) => trip.items.filter((i) => i.meal_id === mealId);
const findMeal = (id) => store.trip?.meals.find((m) => m.id === id);

function mealHtml(trip, meal) {
  const all = ingredientsOf(trip, meal.id);
  const shown = all.filter((i) => matchesFilter(trip, i));
  const packed = all.filter((i) => isPacked(trip, i)).length;
  const linked = meal.meal_id && store.maps.meals.has(meal.meal_id);
  const body = shown.length
    ? shown.map((i) => itemHtml(trip, i, { ingredient: true })).join('')
    : `<li class="item-empty">${all.length ? 'No ingredients match the filter' : 'No ingredients yet'}</li>`;
  return `<div class="meal${all.length && packed === all.length ? ' is-packed' : ''}" data-meal-id="${meal.id}">
    <div class="meal-head">
      <span class="meal-name" title="${esc(meal.notes || meal.display_name)}">${esc(meal.display_name)}</span>
      ${linked ? '' : '<i class="bi bi-bookmark-x text-body-tertiary" title="Not in the library (use the menu to save it)"></i>'}
      ${all.length ? `<span class="cat-progress" title="Ingredients packed">${packed}/${all.length}</span>` : ''}
      <button type="button" class="btn btn-icon" data-act="meal-menu" title="Meal actions" aria-label="Actions for ${esc(meal.display_name)}"><i class="bi bi-three-dots"></i></button>
    </div>
    ${meal.notes ? `<div class="meal-notes">${esc(meal.notes)}</div>` : ''}
    <ul class="items">${body}</ul>
    <form class="quick-add" data-act="quick-add-ingredient" data-key="meal-${meal.id}">
      <input class="form-control form-control-sm" list="ingredientOptions" placeholder="Add ingredient…" aria-label="Add ingredient to ${esc(meal.display_name)}">
    </form>
  </div>`;
}

function slotHtml(trip, day, slot) {
  const meals = trip.meals.filter((m) => m.day === day && m.slot === slot.key);
  return `<div class="meal-slot" data-day="${day}" data-slot="${slot.key}">
    <div class="slot-head">
      <i class="bi ${slot.icon}"></i><span>${slot.label}</span>
      <button type="button" class="btn btn-icon ms-auto" data-act="add-meal" title="Add a ${slot.label.toLowerCase()}" aria-label="Add a meal to ${slot.label}"><i class="bi bi-plus-lg"></i></button>
    </div>
    ${meals.map((m) => mealHtml(trip, m)).join('')}
  </div>`;
}

function dayHtml(trip, day, count) {
  const dated = tripDateDays(trip);
  const after = dated > 0 && day >= dated;
  const empty = !trip.meals.some((m) => m.day === day);
  const removable = day === count - 1 && count > 1 && day >= dated && empty;
  return `<article class="card day-card" data-day="${day}">
    <div class="card-header">
      <span class="cat-name">${esc(mealDayLabel(trip, day))}</span>
      ${after ? '<span class="badge text-bg-secondary-subtle text-secondary-emphasis" title="After the trip\'s end date">after trip</span>' : ''}
      ${removable ? '<button type="button" class="btn btn-icon" data-act="remove-day" title="Remove this day" aria-label="Remove this day"><i class="bi bi-x-lg"></i></button>' : ''}
    </div>
    ${MEAL_SLOTS.map((s) => slotHtml(trip, day, s)).join('')}
  </article>`;
}

export function mealsHtml(trip) {
  const count = mealDayCount(trip);
  const days = Array.from({ length: count }, (_, d) => dayHtml(trip, d, count)).join('');
  const options = store.supplies
    .filter((s) => !s.archived)
    .map((s) => `<option value="${esc(s.display_name)}"></option>`)
    .join('');
  const hint = trip.start_date && trip.end_date ? '' : '<p class="text-body-secondary small mb-2">Set the trip’s dates to label each day, or add days as you need them.</p>';
  return `${hint}<div class="board-grid meal-grid">${days}
      <div class="add-card" data-act="add-day" role="button" tabindex="0">
        <i class="bi bi-plus-lg"></i><span>Add day</span>
        <small>or drag meals from the library onto a slot</small>
      </div>
    </div>
    <datalist id="ingredientOptions">${options}</datalist>`;
}

// --- Drop zones ------------------------------------------------------------------------

/** Slots take library meals; meals take supplies as ingredients. */
export function mealDropZones(root) {
  root.querySelectorAll('.meal-slot').forEach((el) => {
    dropZone(el, {
      accepts: (p) => p.type === 'meal',
      onDrop: (p) => addToTrip('meal', p.id, { day: Number(el.dataset.day), slot: el.dataset.slot }),
    });
  });
  root.querySelectorAll('.meal').forEach((el) => {
    dropZone(el, {
      accepts: (p) => p.type === 'supply',
      onDrop: (p) => addIngredient(el.dataset.mealId, { supply_id: p.id }),
    });
  });
}

// --- Actions ---------------------------------------------------------------------------

async function addIngredient(mealId, body) {
  await tripCall('post', `/meals/${mealId}/ingredients`, body);
  await store.loadAll(); // the library meal (and maybe a new supply) changed too
}

export async function quickAddIngredient(form) {
  const input = form.querySelector('input');
  const name = input.value.trim();
  if (!name) return;
  const mealId = form.closest('.meal').dataset.mealId;
  const match = store.supplies.find((s) => s.display_name.toLowerCase() === name.toLowerCase());
  input.value = '';
  await addIngredient(mealId, match ? { supply_id: match.id } : { new_name: name });
  document.querySelector(`.meal[data-meal-id="${mealId}"] .quick-add input`)?.focus();
}

async function addMeal(slotEl) {
  const body = await chooseMeal(store.trip, Number(slotEl.dataset.day), slotEl.dataset.slot);
  if (!body) return;
  await tripCall('post', '/meals', body);
  if (body.new_name) await store.loadAll();
}

function setDays(n) {
  return tripCall('patch', '', { meal_days: n });
}

async function editMealOnTrip(meal) {
  await formModal({
    title: `Edit ${meal.display_name}`,
    fields: [
      { name: 'display_name', label: 'Name', value: meal.display_name, required: true },
      { name: 'notes', label: 'Notes for this trip', type: 'textarea', value: meal.notes ?? '' },
    ],
    onSubmit: (v) => tripCall('patch', `/meals/${meal.id}`, v),
  });
}

async function moveMeal(meal) {
  const where = await pickMealSlot(store.trip, meal.display_name, { title: `Move “${meal.display_name}” to…`, day: meal.day, slot: meal.slot, submitLabel: 'Move' });
  if (where) await tripCall('patch', `/meals/${meal.id}`, where);
}

async function saveToLibrary(meal) {
  const linked = meal.meal_id && store.maps.meals.get(meal.meal_id);
  if (linked && !(await confirmDialog(`Replace the library meal “${linked.display_name}” with this one’s name and ingredients?`, { title: 'Save to library', confirmLabel: 'Save', danger: false }))) return;
  await api.post(`/trips/${store.trip.id}/meals/${meal.id}/save-to-library`);
  await store.loadAll();
  toast(`Saved “${meal.display_name}” to the library.`, 'success');
}

async function removeMeal(meal) {
  const n = ingredientsOf(store.trip, meal.id).length;
  if (n && !(await confirmDialog(`Remove “${meal.display_name}” and its ${n} ingredient${n === 1 ? '' : 's'} from this trip? The library meal stays.`))) return;
  await tripCall('del', `/meals/${meal.id}`);
}

export function mealMenu(anchor, mealId) {
  const meal = findMeal(mealId);
  if (!meal) return;
  const linked = meal.meal_id && store.maps.meals.has(meal.meal_id);
  const items = ingredientsOf(store.trip, meal.id);
  const allPacked = items.length > 0 && items.every((i) => i.contributions.length && i.contributions.every((c) => c.packed));
  showContextMenu(anchor, [
    { label: 'Edit…', icon: 'bi-pencil', action: () => editMealOnTrip(meal) },
    { label: 'Move to…', icon: 'bi-calendar-event', action: () => moveMeal(meal) },
    {
      label: allPacked ? 'Unpack ingredients' : 'Pack claimed ingredients',
      icon: 'bi-check2-square',
      disabled: !items.some((i) => i.contributions.length),
      action: async () => {
        await Promise.allSettled(items.filter((i) => i.contributions.length).map((i) => api.patch(`/trips/${store.trip.id}/items/${i.id}`, { packed: !allPacked })));
        store.setTrip(await api.get(`/trips/${store.trip.id}`));
      },
    },
    { label: linked ? 'Save ingredients to library' : 'Save to library', icon: 'bi-bookmark-plus', action: () => saveToLibrary(meal) },
    { label: 'Edit library meal…', icon: 'bi-egg-fried', disabled: !linked, action: () => editEntity('meal', meal.meal_id) },
    'divider',
    { label: 'Remove from trip', icon: 'bi-trash', danger: true, action: () => removeMeal(meal) },
  ]);
}

/** Click actions owned by the meal planner. Returns true when handled. */
export function handleMealClick(act, el) {
  const trip = store.trip;
  switch (act) {
    case 'add-meal':
      addMeal(el.closest('.meal-slot'));
      return true;
    case 'meal-menu':
      mealMenu(el, el.closest('.meal').dataset.mealId);
      return true;
    case 'add-day':
      setDays(mealDayCount(trip) + 1);
      return true;
    case 'remove-day':
      setDays(mealDayCount(trip) - 1);
      return true;
    default:
      return false;
  }
}
