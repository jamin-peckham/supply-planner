// "What did I forget?": a quick way to log what someone wished they'd brought on a trip,
// and to be reminded about it on later trips.
//
// On a trip: a panel with one autocomplete box. Type, Enter, next one; each entry is a
// chip with ✕ to undo. It opens by itself once the trip has started, otherwise it is
// one tap away (header button, trip menu, or "I forgot this" on an item's menu).
// On other trips: a reminder strip lists what was forgotten elsewhere and isn't on
// this trip yet, with one tap to add each (or all), and ✕ to skip it for this trip.
// Items that were forgotten before carry a small flag.
import { api } from './api.js';
import { announceAdds } from './actions.js';
import { store, visibleItems } from './store.js';
import { esc, initials, storage } from './ui.js';

const openKey = (tripId) => `forgotOpen:${tripId}`;
const today = () => new Date().toLocaleDateString('en-CA'); // YYYY-MM-DD, local time

/** Open if the person said so; otherwise once the trip has started, or has entries. */
export function isOpen(trip) {
  const saved = storage.get(openKey(trip.id));
  if (saved !== null) return saved;
  return (trip.forgotten?.length ?? 0) > 0 || (!!trip.start_date && trip.start_date <= today());
}

export function setOpen(trip, open) {
  storage.set(openKey(trip.id), open);
}

/** supply id -> the other trips it was forgotten on. */
function forgottenElsewhere(tripId) {
  const out = new Map();
  for (const t of store.trips) {
    if (t.id === tripId) continue;
    for (const f of t.forgotten ?? []) {
      if (!out.has(f.supply_id)) out.set(f.supply_id, []);
      out.get(f.supply_id).push(t);
    }
  }
  return out;
}

const tripList = (trips) => trips.map((t) => t.display_name).join(', ');

/** Supplies forgotten on other trips that aren't on this one and weren't skipped. */
export function reminders(trip) {
  const onTrip = new Set(visibleItems(trip).map((i) => i.supply_id));
  const skipped = new Set(trip.skipped_reminders ?? []);
  return [...forgottenElsewhere(trip.id)]
    .map(([id, trips]) => ({ supply: store.maps.supplies.get(id), trips }))
    .filter(({ supply }) => supply && !supply.archived && !onTrip.has(supply.id) && !skipped.has(supply.id))
    .sort((a, b) => a.supply.display_name.localeCompare(b.supply.display_name, undefined, { sensitivity: 'base' }));
}

/** A small flag after an item's name when its supply was forgotten on another trip. */
export function itemFlagHtml(trip, item) {
  const trips = forgottenElsewhere(trip.id).get(item.supply_id);
  if (!trips) return '';
  const title = `Forgotten before: ${tripList(trips)}`;
  return `<i class="bi bi-exclamation-diamond-fill forgot-flag" title="${esc(title)}" aria-label="${esc(title)}"></i>`;
}

export function entryFor(trip, supplyId) {
  return (trip.forgotten ?? []).find((f) => f.supply_id === supplyId) ?? null;
}

export function toggleButtonHtml(trip) {
  const n = trip.forgotten?.length ?? 0;
  const open = isOpen(trip);
  return `<button type="button" class="btn btn-sm btn-outline-secondary forgot-toggle${open ? ' active' : ''}" data-act="forgot-toggle"
    aria-pressed="${open}" aria-controls="forgotPanel" title="Log what you wished you'd brought">
    <i class="bi bi-patch-question"></i><span>What did I forget?</span>${n ? `<span class="badge rounded-pill text-bg-secondary">${n}</span>` : ''}</button>`;
}

function panelHtml(trip) {
  const entries = (trip.forgotten ?? [])
    .map((f) => {
      const name = store.name('supplies', f.supply_id);
      const who = f.by ? store.name('users', f.by) : null;
      return `<span class="forgot-chip" title="${esc(`${name}${who ? ` · ${who}` : ''} · ${f.at}`)}">
        ${who ? `<span class="avatar">${esc(initials(who))}</span>` : ''}${esc(name)}
        <button type="button" class="btn-close" data-act="forgot-remove" data-id="${f.id}" aria-label="Remove ${esc(name)}"></button></span>`;
    })
    .join('');
  const options = store.supplies
    .filter((s) => !s.archived && !entryFor(trip, s.id))
    .map((s) => `<option value="${esc(s.display_name)}"></option>`)
    .join('');
  return `<section class="forgot-panel" id="forgotPanel" aria-label="What did I forget?">
    <div class="d-flex align-items-center gap-2">
      <i class="bi bi-patch-question"></i>
      <h2 class="h6 mb-0">What did I forget?</h2>
      <button type="button" class="btn-close ms-auto" data-act="forgot-toggle" aria-label="Close"></button>
    </div>
    <form class="forgot-add" data-act="forgot-add" data-focus-key="forgot">
      <input class="form-control form-control-sm" list="forgotOptions" placeholder="Something you wished you'd brought…" aria-label="Forgotten item" autocomplete="off" enterkeyhint="done">
      <datalist id="forgotOptions">${options}</datalist>
      <button type="submit" class="btn btn-sm btn-primary" aria-label="Log it"><i class="bi bi-plus-lg"></i></button>
    </form>
    ${entries ? `<div class="forgot-chips">${entries}</div>` : ''}
    <p class="small text-body-secondary mb-0">Logged items go on the list when you reuse this trip as a template, and other trips get a reminder.</p>
  </section>`;
}

function reminderHtml(trip) {
  const list = reminders(trip);
  if (!list.length) return '';
  const chips = list
    .map(({ supply, trips }) => {
      const title = `Forgotten on ${tripList(trips)}. Tap to add to this trip.`;
      return `<span class="reminder-chip">
        <button type="button" class="btn btn-sm" data-act="reminder-add" data-id="${supply.id}" title="${esc(title)}"><i class="bi bi-plus-lg"></i>${esc(supply.display_name)}</button>
        <button type="button" class="btn-close" data-act="reminder-skip" data-id="${supply.id}" title="Not needed on this trip" aria-label="Don't remind me about ${esc(supply.display_name)} on this trip"></button>
      </span>`;
    })
    .join('');
  return `<section class="forgot-reminders" aria-label="Forgotten on other trips">
    <span class="reminder-label"><i class="bi bi-exclamation-diamond-fill"></i> Forgotten before:</span>
    ${chips}
    ${list.length > 1 ? '<button type="button" class="btn btn-sm btn-link" data-act="reminder-add-all">Add all</button>' : ''}
  </section>`;
}

/** Everything this feature puts between the trip header and the cards. */
export function forgotHtml(trip) {
  return `${reminderHtml(trip)}${isOpen(trip) ? panelHtml(trip) : ''}`;
}

const tripPath = () => `/trips/${store.trip.id}`;

/** Log a forgotten supply by id, or by name (new names join the library). */
export async function logForgotten(ref) {
  const body = ref.supply_id ? { supply_id: ref.supply_id } : { new_name: ref.name };
  const known = ref.supply_id || store.supplies.some((s) => s.display_name.toLowerCase() === ref.name.toLowerCase());
  store.setTrip(await api.post(`${tripPath()}/forgotten`, { ...body, by: store.currentUserId }));
  if (!known) await store.loadAll(); // a new library supply: refresh so the sidebar shows it
}

export async function submitForgot(form) {
  const input = form.querySelector('input');
  const name = input.value.trim();
  if (!name) return;
  input.value = '';
  const match = store.supplies.find((s) => !s.archived && s.display_name.toLowerCase() === name.toLowerCase());
  await logForgotten(match ? { supply_id: match.id } : { name });
}

async function addReminders(ids) {
  const base = tripPath();
  const before = store.trip;
  let trip = null;
  for (const id of ids) trip = await api.post(`${base}/items`, { supply_id: id });
  if (!trip) return;
  store.setTrip(trip);
  announceAdds(before, trip);
}

/** Handle this feature's data-act clicks. Returns false for anything else. */
export function handleForgotAction(act, el) {
  const trip = store.trip;
  switch (act) {
    case 'forgot-toggle':
      setOpen(trip, !isOpen(trip));
      store.emit();
      if (isOpen(trip)) document.querySelector('.forgot-add input')?.focus();
      return true;
    case 'forgot-remove':
      api.del(`${tripPath()}/forgotten/${el.dataset.id}`).then((t) => store.setTrip(t));
      return true;
    case 'reminder-add':
      addReminders([el.dataset.id]);
      return true;
    case 'reminder-add-all':
      addReminders(reminders(trip).map((r) => r.supply.id));
      return true;
    case 'reminder-skip':
      api.put(`${tripPath()}/reminders`, { supply_id: el.dataset.id }).then((t) => store.setTrip(t));
      return true;
    default:
      return false;
  }
}

/** Open the panel and put the cursor in its box (from the trip menu). */
export function openForgot() {
  setOpen(store.trip, true);
  store.emit();
  document.querySelector('.forgot-add input')?.focus();
}
