// Meal planner: the trip's days, each with breakfast, lunch and dinner slots holding
// meals. Each meal has an owner and a simple ingredient checklist (checked or not),
// separate from the trip's supply items.
import { addToTrip, editEntity, removeWithUndo, tripCall } from './actions.js';
import { api } from './api.js';
import { mineFilterOn } from './board.js';
import { showContextMenu } from './contextMenu.js';
import { dropZone } from './dnd.js';
import { chooseMeal, confirmDialog, formModal, pickMealSlot } from './modals.js';
import { MEAL_SLOTS, mealDayCount, mealDayLabel, store, tripDateDays } from './store.js';
import { esc, initials, storage, toast } from './ui.js';

// Meals whose ingredients are folded away. Remembered per browser by trip-meal id.
const collapsed = new Set(storage.get('collapsedMeals', []));

const findMeal = (id) => store.trip?.meals.find((m) => m.id === id);

function ingredientHtml(meal, x) {
  const id = `ing-${x.id}`;
  return `<li class="ingredient${x.checked ? ' is-checked' : ''}" data-ingredient-id="${x.id}">
    <input class="form-check-input mt-0" type="checkbox" id="${id}" data-act="ingredient-check"${x.checked ? ' checked' : ''}>
    <label class="ingredient-name" for="${id}">${esc(x.name)}</label>
    ${x.amount ? `<span class="ingredient-amount">${esc(x.amount)}</span>` : ''}
    <button type="button" class="btn btn-icon" data-act="ingredient-edit" title="Edit" aria-label="Edit ${esc(x.name)}"><i class="bi bi-pencil"></i></button>
    <button type="button" class="btn btn-icon" data-act="ingredient-remove" title="Remove" aria-label="Remove ${esc(x.name)}"><i class="bi bi-x-lg"></i></button>
  </li>`;
}

function mealHtml(trip, meal) {
  const all = meal.ingredients;
  const done = all.filter((x) => x.checked).length;
  const linked = meal.meal_id && store.maps.meals.has(meal.meal_id);
  const open = !collapsed.has(meal.id);
  const toggle = `${open ? 'Hide' : 'Show'} ingredients of ${meal.display_name}`;
  return `<div class="meal${all.length && done === all.length ? ' is-done' : ''}${open ? '' : ' is-collapsed'}" data-meal-id="${meal.id}">
    <div class="meal-head">
      <button type="button" class="btn btn-icon meal-toggle" data-act="meal-toggle" aria-expanded="${open}" title="${esc(toggle)}" aria-label="${esc(toggle)}">
        <i class="bi bi-chevron-right lib-chevron"></i></button>
      <span class="meal-name" data-act="meal-toggle" title="${esc(meal.notes || meal.display_name)}">${esc(meal.display_name)}</span>
      ${linked ? '' : '<i class="bi bi-bookmark-x text-body-tertiary" title="Not in the library (use the menu to save it)"></i>'}
      ${all.length ? `<span class="cat-progress" title="Ingredients checked off">${done}/${all.length}</span>` : ''}
      ${ownerHtml(meal)}
      <button type="button" class="btn btn-icon" data-act="meal-menu" title="Meal actions" aria-label="Actions for ${esc(meal.display_name)}"><i class="bi bi-three-dots"></i></button>
    </div>
    ${
      open
        ? `${meal.notes ? `<div class="meal-notes">${esc(meal.notes)}</div>` : ''}
    <ul class="ingredients">${all.length ? all.map((x) => ingredientHtml(meal, x)).join('') : '<li class="item-empty">No ingredients yet</li>'}</ul>
    <form class="quick-add" data-act="quick-add-ingredient" data-focus-key="meal-${meal.id}">
      <input class="form-control form-control-sm" list="ingredientOptions" placeholder="Add ingredient (e.g. Eggs, 6)" aria-label="Add ingredient to ${esc(meal.display_name)}">
    </form>`
        : ''
    }
  </div>`;
}

/** Who is in charge of the meal: their initials, or a button to pick someone. */
function ownerHtml(meal) {
  if (!meal.owner_id) {
    return '<button type="button" class="chip chip-slot meal-owner" data-act="meal-owner" title="Nobody owns this meal yet. Tap to assign." aria-label="Assign an owner"><i class="bi bi-person-plus"></i></button>';
  }
  const who = store.name('users', meal.owner_id);
  const title = `${who} owns this meal. Tap to change.`;
  return `<button type="button" class="chip chip-owned meal-owner${meal.owner_id === store.currentUserId ? ' is-me' : ''}" data-act="meal-owner"
    title="${esc(title)}" aria-label="${esc(title)}"><i class="bi bi-person-fill"></i>${esc(initials(who))}</button>`;
}

function slotHtml(trip, day, slot) {
  const mine = mineFilterOn();
  const meals = trip.meals.filter((m) => m.day === day && m.slot === slot.key && (!mine || m.owner_id === store.currentUserId));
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
  // Suggest ingredient names used in any library meal or trip.
  const known = new Map();
  for (const x of [...store.meals.flatMap((m) => m.ingredients), ...store.trips.flatMap((t) => t.meals.flatMap((m) => m.ingredients))]) {
    if (!known.has(x.name.toLowerCase())) known.set(x.name.toLowerCase(), x.name);
  }
  const options = [...known.values()]
    .sort((a, b) => a.localeCompare(b))
    .map((n) => `<option value="${esc(n)}"></option>`)
    .join('');
  const hint = trip.start_date && trip.end_date ? '' : '<span class="text-body-secondary small">Set the trip’s dates to label each day, or add days as you need them.</span>';
  const fold = trip.meals.length
    ? `<div class="btn-group btn-group-sm ms-auto">
        <button type="button" class="btn btn-outline-secondary" data-act="expand-meals" title="Show every meal's ingredients"><i class="bi bi-arrows-expand"></i> Expand all</button>
        <button type="button" class="btn btn-outline-secondary" data-act="collapse-meals" title="Hide every meal's ingredients"><i class="bi bi-arrows-collapse"></i> Collapse all</button>
      </div>`
    : '';
  return `${hint || fold ? `<div class="meal-toolbar">${hint}${fold}</div>` : ''}<div class="board-grid meal-grid">${days}
      <div class="add-card" data-act="add-day" role="button" tabindex="0">
        <i class="bi bi-plus-lg"></i><span>Add day</span>
        <small>or drag meals from the library onto a slot</small>
      </div>
    </div>
    <datalist id="ingredientOptions">${options}</datalist>`;
}

// --- Drop zones ------------------------------------------------------------------------

/** Slots take library meals dragged from the sidebar. */
export function mealDropZones(root) {
  root.querySelectorAll('.meal-slot').forEach((el) => {
    dropZone(el, {
      accepts: (p) => p.type === 'meal',
      onDrop: (p) => addToTrip('meal', p.id, { day: Number(el.dataset.day), slot: el.dataset.slot }),
    });
  });
}

// --- Actions ---------------------------------------------------------------------------

async function addIngredient(mealId, body) {
  const meal = findMeal(mealId);
  await tripCall('post', `/meals/${mealId}/ingredients`, body);
  if (meal?.meal_id) await store.loadAll(); // the library meal learned it too
}

/** "Eggs, 6" is the name Eggs with the amount 6; without a comma it's just a name. */
function parseIngredient(text) {
  const i = text.indexOf(',');
  return i < 0 ? { name: text.trim(), amount: '' } : { name: text.slice(0, i).trim(), amount: text.slice(i + 1).trim() };
}

export async function quickAddIngredient(form) {
  const input = form.querySelector('input');
  const body = parseIngredient(input.value);
  if (!body.name) return;
  const mealId = form.closest('.meal').dataset.mealId;
  input.value = '';
  await addIngredient(mealId, body);
  document.querySelector(`.meal[data-meal-id="${mealId}"] .quick-add input`)?.focus();
}

const ingredientPath = (meal, id) => `/meals/${meal.id}/ingredients/${id}`;

async function editIngredient(meal, x) {
  await formModal({
    title: `Edit ${x.name}`,
    fields: [
      { name: 'name', label: 'Ingredient', value: x.name, required: true },
      { name: 'amount', label: 'Amount', value: x.amount, placeholder: 'e.g. 2 lb, 1 can, 6' },
    ],
    onSubmit: (v) => tripCall('patch', ingredientPath(meal, x.id), v),
  });
}

const setOwner = (meal, userId) => tripCall('patch', `/meals/${meal.id}`, { owner_id: userId });

function ownerMenu(anchor, meal) {
  const trip = store.trip;
  const self = store.currentUserId;
  const pick = (id) => () => setOwner(meal, id);
  const others = store.users.filter((u) => !trip.member_ids.includes(u.id) && u.id !== self);
  showContextMenu(anchor, [
    { header: 'Who owns this meal?' },
    ...(self ? [{ label: `Me (${store.name('users', self)})`, icon: 'bi-person-check', disabled: meal.owner_id === self, action: pick(self) }, 'divider'] : []),
    ...(trip.member_ids.some((id) => id !== self) ? [{ header: 'Members' }] : []),
    ...trip.member_ids
      .filter((id) => id !== self)
      .map((id) => ({ label: store.name('users', id), icon: 'bi-person', disabled: meal.owner_id === id, action: pick(id) })),
    ...(others.length ? [{ header: 'Others (joins the trip)' }] : []),
    ...others.map((u) => ({ label: u.display_name, icon: 'bi-person-plus', action: pick(u.id) })),
    ...(meal.owner_id ? ['divider', { label: 'No owner', icon: 'bi-person-dash', action: pick(null) }] : []),
  ]);
}

function toggleMeal(id) {
  if (collapsed.has(id)) collapsed.delete(id);
  else collapsed.add(id);
  // Forget meals that no longer exist, so the list doesn't grow forever.
  const known = new Set(store.trips.flatMap((t) => t.meals.map((m) => m.id)));
  storage.set('collapsedMeals', [...collapsed].filter((x) => known.has(x)));
}

/** Fold or unfold every meal on the trip. */
export function setAllMealsCollapsed(on) {
  for (const m of store.trip?.meals ?? []) on ? collapsed.add(m.id) : collapsed.delete(m.id);
  storage.set('collapsedMeals', [...collapsed]);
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
  const n = meal.ingredients.length;
  if (n && !(await confirmDialog(`Remove “${meal.display_name}” and its ${n} ingredient${n === 1 ? '' : 's'} from this trip? The library meal stays.`))) return;
  const message = `Removed “${meal.display_name}” from the meal plan.`;
  await removeWithUndo('del', `/meals/${meal.id}`, undefined, message, (r) => r.meals.some((m) => m.id === meal.id));
}

export function mealMenu(anchor, mealId) {
  const meal = findMeal(mealId);
  if (!meal) return;
  const linked = meal.meal_id && store.maps.meals.has(meal.meal_id);
  const allChecked = meal.ingredients.length > 0 && meal.ingredients.every((x) => x.checked);
  showContextMenu(anchor, [
    { label: 'Edit…', icon: 'bi-pencil', action: () => editMealOnTrip(meal) },
    { label: 'Move to…', icon: 'bi-calendar-event', action: () => moveMeal(meal) },
    { label: meal.owner_id ? `Owner: ${store.name('users', meal.owner_id)}…` : 'Assign owner…', icon: 'bi-person', action: () => ownerMenu(anchor, meal) },
    { label: collapsed.has(meal.id) ? 'Show ingredients' : 'Hide ingredients', icon: 'bi-arrows-collapse', action: () => {
        toggleMeal(meal.id);
        store.emit();
      },
    },
    {
      label: allChecked ? 'Uncheck all ingredients' : 'Check all ingredients',
      icon: 'bi-check2-square',
      disabled: !meal.ingredients.length,
      action: () => tripCall('put', `/meals/${meal.id}/checked`, { checked: !allChecked }),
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
    case 'meal-toggle':
      toggleMeal(el.closest('.meal').dataset.mealId);
      store.emit();
      return true;
    case 'ingredient-check':
    case 'ingredient-edit':
    case 'ingredient-remove': {
      const meal = findMeal(el.closest('.meal').dataset.mealId);
      const x = meal?.ingredients.find((i) => i.id === el.closest('.ingredient').dataset.ingredientId);
      if (!x) return true;
      if (act === 'ingredient-check') tripCall('patch', ingredientPath(meal, x.id), { checked: el.checked });
      else if (act === 'ingredient-edit') editIngredient(meal, x);
      else tripCall('del', ingredientPath(meal, x.id));
      return true;
    }
    case 'meal-owner': {
      const meal = findMeal(el.closest('.meal').dataset.mealId);
      if (meal) ownerMenu(el, meal);
      return true;
    }
    case 'collapse-meals':
    case 'expand-meals':
      setAllMealsCollapsed(act === 'collapse-meals');
      store.emit();
      return true;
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
