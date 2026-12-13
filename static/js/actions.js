// Operations shared by the sidebar and the board: create, edit, remove and
// "add to trip" (or, while the set editor is open, "add to set") for every library object type.
import { api } from './api.js';
import { mineFilterOn } from './board.js';
import * as modals from './modals.js';
import { restockMenuItems } from './restock.js';
import { addToSet } from './setEditor.js';
import { store } from './store.js';
import { toast } from './ui.js';

export const TYPES = {
  trip: { label: 'Trip', path: 'trips', map: 'trips', edit: modals.editTrip },
  user: { label: 'User', path: 'users', map: 'users', edit: modals.editUser },
  category: { label: 'Category', path: 'categories', map: 'categories', edit: modals.editCategory },
  supply: { label: 'Supply', path: 'supplies', map: 'supplies', edit: modals.editSupply },
  set: { label: 'Standard set', path: 'standard-sets', map: 'sets', edit: modals.editSet },
  meal: { label: 'Meal', path: 'meals', map: 'meals', edit: modals.editMeal },
};

const get = (type, id) => store.maps[TYPES[type].map].get(id);

function requireTrip() {
  if (!store.trip) {
    toast('Open or create a trip first.', 'warning');
    return null;
  }
  return store.trip;
}

/** `preset` pre-fills the form, e.g. a supply's default category. */
export async function createEntity(type, preset) {
  const created = await TYPES[type].edit(null, preset);
  if (!created) return;
  await store.loadAll();
  if (type === 'trip') store.openTrip(created.id);
  if (type === 'set') store.openSet(created.id); // fill it in on the set editor
  if (type === 'user' && !store.currentUserId) store.setCurrentUser(created.id);
}

export async function editEntity(type, id) {
  if (type === 'set') return store.openSet(id); // sets are edited on their own board
  const obj = get(type, id);
  if (obj && (await TYPES[type].edit(obj))) await store.loadAll();
}

const REMOVE_MESSAGES = {
  trip: (n) => `Delete the trip “${n}”? This cannot be undone.`,
  user: (n) => `Remove ${n}? They will leave every trip and their items become unassigned.`,
  category: (n) => `Delete the category “${n}”? Its supplies move to Uncategorized in the library, trips and sets.`,
  supply: (n) => `Delete the supply “${n}”? If a trip or set still uses it, it is archived instead.`,
  set: (n) => `Delete the standard set “${n}”? Trips it was applied to are not changed.`,
  meal: (n) => `Delete the meal “${n}” from the library? Trips that use it keep their copy.`,
};

export async function removeEntity(type, id) {
  const obj = get(type, id);
  if (!obj) return;
  if (!(await modals.confirmDialog(REMOVE_MESSAGES[type](obj.display_name)))) return;
  const result = await api.del(`/${TYPES[type].path}/${id}`);
  if (type === 'supply' && result?.archived) toast(`“${obj.display_name}” is still used, so it was archived.`, 'info');
  if (type === 'trip' && store.trip?.id === id) store.openTrip(null);
  if (type === 'set' && store.set?.id === id) store.openSet(null);
  if (type === 'user' && store.currentUserId === id) store.setCurrentUser(null);
  await store.loadAll();
}

/**
 * Put a library object onto the open trip. `categoryId` targets a specific card for
 * supplies; `day` and `slot` a meal slot for meals (asked for when not given).
 */
export async function addToTrip(type, id, { categoryId, beforeId, day, slot } = {}) {
  if (type === 'trip') return store.openTrip(id);
  if (store.set && (type === 'supply' || type === 'category')) return addToSet(type, id, { categoryId });
  if (type === 'set' && !store.trip) return store.openSet(id); // nothing to apply it to: open it instead
  const trip = requireTrip();
  if (!trip) return;
  const base = `/trips/${trip.id}`;
  let updated;
  switch (type) {
    case 'user':
      updated = await api.post(`${base}/members/${id}`);
      break;
    case 'category':
      updated = await api.post(`${base}/categories`, { category_id: id });
      break;
    case 'supply':
      updated = await api.post(`${base}/items`, { supply_id: id, category_id: categoryId ?? null, before_id: beforeId ?? null, ...personalAdd() });
      break;
    case 'set':
      updated = await api.post(`${base}/apply-set/${id}`);
      break;
    case 'meal': {
      const where = slot ? { day, slot } : await modals.pickMealSlot(trip, store.name('meals', id));
      if (!where) return;
      updated = await api.post(`${base}/meals`, { meal_id: id, owner_id: store.currentUserId ?? null, ...where });
      toast(`Added “${store.name('meals', id)}” to the meal plan.`, 'success');
      break;
    }
    default:
      return;
  }
  store.setTrip(updated);
  if (type !== 'meal') announceAdds(trip, updated, { set: type === 'set' ? store.name('sets', id) : null });
}

// --- Toasts for trip changes ---------------------------------------------------------

const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;

/**
 * One toast saying what an add changed on the trip: new items, raised counts, new
 * cards, new members. Bulk adds get a single summary. Nothing changed, no toast.
 */
export function announceAdds(before, after, { set = null } = {}) {
  if (!before || !after || before.id !== after.id) return;
  const old = new Map(before.items.map((i) => [i.id, i]));
  const added = after.items.filter((i) => !old.has(i.id));
  const raised = after.items.filter((i) => old.has(i.id) && !i.per_person && i.count > old.get(i.id).count);
  const cards = after.category_ids.filter((c) => !before.category_ids.includes(c));
  const members = after.member_ids.filter((u) => !before.member_ids.includes(u));
  const supply = (i) => store.name('supplies', i.supply_id);
  let message;
  if (set) {
    message = `Applied “${set}”: ${added.length ? `added ${plural(added.length, 'item')}` : 'nothing new to add'}.`;
  } else if (added.length === 1 && !raised.length) {
    const [i] = added;
    message = `Added ${supply(i)} to ${store.name('categories', i.category_id)}${i.personal_to ? ', just for you' : ''}.`;
  } else if (raised.length === 1 && !added.length) {
    message = `${supply(raised[0])}: now ${raised[0].count} needed.`;
  } else if (added.length || raised.length) {
    message = [added.length && `Added ${plural(added.length, 'item')}`, raised.length && `raised ${plural(raised.length, 'count')}`]
      .filter(Boolean)
      .join(', ');
    message = `${message[0].toUpperCase()}${message.slice(1)}.`;
  } else if (cards.length) {
    message = cards.length === 1 ? `Added the ${store.name('categories', cards[0])} card.` : `Added ${plural(cards.length, 'card')}.`;
  } else if (members.length) {
    message = `${members.map((u) => store.name('users', u)).join(', ')} joined the trip.`;
  }
  if (message) toast(message, 'success');
}

/**
 * Run a removal on the open trip, then toast `message` with an Undo button that puts
 * back what the server recorded (trip.removed). `isMine(removal)` picks our removal.
 */
export async function removeWithUndo(method, path, body, message, isMine) {
  const trip = requireTrip();
  if (!trip) return;
  const updated = await api[method](`/trips/${trip.id}${path}`, body);
  store.setTrip(updated);
  const removal = [...(updated.removed ?? [])].reverse().find(isMine);
  const undo = removal && {
    label: 'Undo',
    run: async () => {
      const restored = await api.post(`/trips/${trip.id}/removed/${removal.id}/restore`);
      if (store.trip?.id === trip.id) store.setTrip(restored);
    },
  };
  toast(message, 'secondary', { action: undo });
}

/** Take items off the open trip (one undo for all of them). */
export function removeItems(ids) {
  const items = ids.map((id) => store.trip?.items.find((i) => i.id === id)).filter(Boolean);
  if (!items.length) return;
  const message = items.length === 1 ? `Removed ${store.name('supplies', items[0].supply_id)}.` : `Removed ${plural(items.length, 'item')}.`;
  const wanted = new Set(items.map((i) => i.id));
  return removeWithUndo('post', '/items/remove', { item_ids: [...wanted] }, message, (r) => r.items.some((i) => wanted.has(i.id)));
}

/** In the Mine view, what you add goes on your own list (only you see it). */
export const personalAdd = () => (mineFilterOn() ? { owner_id: store.currentUserId, personal: true } : {});

/** Run a trip mutation and push the returned trip into the store. */
export async function tripCall(method, path, body) {
  const trip = requireTrip();
  if (!trip) return;
  store.setTrip(await api[method](`/trips/${trip.id}${path}`, body));
}

export function entityMenu(type, id) {
  const obj = get(type, id);
  if (!obj) return [];
  const isOpenTrip = type === 'trip' && store.trip?.id === id;
  const toSet = !!store.set && (type === 'supply' || type === 'category');
  const items =
    type === 'set'
      ? [
          { label: store.set?.id === id ? 'Editing now' : 'Edit set', icon: 'bi-pencil-square', disabled: store.set?.id === id, action: () => store.openSet(id) },
          { label: 'Apply to open trip', icon: 'bi-plus-lg', disabled: !store.trip, action: () => addToTrip(type, id) },
        ]
      : [
          {
            label: type === 'trip' ? (isOpenTrip ? 'Already open' : 'Open') : toSet ? 'Add to set' : 'Add to trip',
            icon: type === 'trip' ? 'bi-box-arrow-in-right' : 'bi-plus-lg',
            disabled: isOpenTrip || (type !== 'trip' && !toSet && !store.trip),
            action: () => addToTrip(type, id),
          },
          { label: 'Edit…', icon: 'bi-pencil', action: () => editEntity(type, id) },
        ];
  if (type === 'trip') {
    items.push(
      { label: 'Use as template…', icon: 'bi-copy', action: () => cloneFrom(obj) },
      { label: 'Save as standard set…', icon: 'bi-collection', action: () => saveAsSet(obj) },
    );
  }
  if (type === 'category') {
    items.push({
      label: 'New supply in this category…',
      icon: 'bi-backpack',
      action: () => createEntity('supply', { default_category_id: id }),
    });
  }
  if (type === 'supply') items.push(...restockMenuItems(obj));
  if (type === 'supply' && (obj.personal_to || store.currentUserId)) {
    const mine = !!obj.personal_to;
    items.push({
      label: mine ? 'Share with everyone' : 'Just for me',
      icon: mine ? 'bi-unlock' : 'bi-lock',
      action: async () => {
        await api.patch(`/supplies/${id}`, mine ? { personal_to: null } : { personal_to: store.currentUserId, per_person: false });
        await store.loadAll();
        toast(mine ? `${obj.display_name} is shared with everyone again` : `${obj.display_name} is just for you now`);
      },
    });
  }
  if (type === 'user') {
    items.push({
      label: store.currentUserId === id ? 'This is me' : 'Set as me',
      icon: 'bi-person-check',
      disabled: store.currentUserId === id,
      action: () => store.setCurrentUser(id),
    });
  }
  items.push('divider', {
    label: type === 'category' && obj.builtin ? 'Built-in (cannot delete)' : 'Remove…',
    icon: 'bi-trash',
    danger: true,
    disabled: type === 'category' && obj.builtin,
    action: () => removeEntity(type, id),
  });
  return items;
}

export async function cloneFrom(trip) {
  const created = await modals.cloneTrip(trip);
  if (!created) return;
  await store.loadAll();
  store.openTrip(created.id);
}

export async function saveAsSet(trip) {
  const created = await modals.setFromTrip(trip);
  if (!created) return;
  await store.loadAll();
  toast(`Saved “${created.display_name}” as a standard set.`, 'success', { action: { label: 'Edit set', run: () => store.openSet(created.id) } });
}
