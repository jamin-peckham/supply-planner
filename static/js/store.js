// Client-side state: the library cache, the open trip (or standard set) and the current user.
// Polls /api/revision and refetches only the collections and trips that changed.
import { api } from './api.js';
import { storage } from './ui.js';

export const UNCATEGORIZED_ID = '00000000-0000-0000-0000-000000000001';
const POLL_MS = 3000; // while someone is using the page
const IDLE_POLL_MS = 15000; // after IDLE_AFTER_MS without input
const IDLE_AFTER_MS = 2 * 60 * 1000;
const MAX_BACKOFF_MS = 60000; // while the server is unreachable
const TRIP_FETCH_LIMIT = 5; // more changed trips than this: refetch the list in one go

// Collections synced as a whole: revision kind -> API path. Trips sync per trip.
const COLLECTIONS = {
  users: '/users',
  categories: '/categories',
  supplies: '/supplies?include_archived=true',
  standard_sets: '/standard-sets',
  meals: '/meals',
};
const STORE_KEY = { users: 'users', categories: 'categories', supplies: 'supplies', standard_sets: 'sets', meals: 'meals', trips: 'trips' };

const byId = (list) => new Map(list.map((o) => [o.id, o]));

export const store = {
  users: [],
  categories: [],
  supplies: [],
  sets: [],
  meals: [],
  trips: [],
  maps: { users: new Map(), categories: new Map(), supplies: new Map(), sets: new Map(), meals: new Map(), trips: new Map() },
  trip: null,
  set: null, // the standard set open in the set editor (instead of a trip)
  currentUserId: storage.get('currentUserId'),
  revision: null,
  revisions: null, // last /api/revision response the cache matches
  // Re-renders are deferred while the user is mid-interaction (drag, modal, menu).
  busy: 0,
  _pendingRender: false,
  _listeners: [],

  subscribe(fn) {
    this._listeners.push(fn);
  },

  emit() {
    if (this.busy > 0) {
      this._pendingRender = true;
      return;
    }
    this._pendingRender = false;
    for (const fn of this._listeners) fn(this);
  },

  hold() {
    this.busy += 1;
  },

  release() {
    this.busy = Math.max(0, this.busy - 1);
    if (this.busy === 0 && this._pendingRender) this.emit();
  },

  name(kind, id) {
    return this.maps[kind].get(id)?.display_name ?? '(deleted)';
  },

  // Brings the cache up to date with the server. The first call fetches everything;
  // later calls ask /api/revision what changed and refetch only those collections
  // and trips. Calls never overlap: one made while a sync runs waits for it, then syncs.
  loadAll({ quiet = false } = {}) {
    const run = () => this._sync(quiet);
    this._syncing = (this._syncing ?? Promise.resolve()).then(run, run);
    return this._syncing;
  },

  async _sync(quiet) {
    const get = (path) => api.get(path, { quiet });
    // Read revisions before data, so a change racing with the fetch is seen next time.
    const rev = await get('/revision');
    const old = this.revisions;
    if (old && rev.revision === old.revision) return;
    const stale = (kind) => !old || rev.kinds[kind] !== old.kinds[kind];

    const fetches = {};
    for (const [kind, path] of Object.entries(COLLECTIONS)) {
      if (stale(kind)) fetches[kind] = get(path);
    }
    let tripUpdates = null;
    if (stale('trips')) {
      const changed = Object.keys(rev.trips).filter((id) => !old || old.trips[id] !== rev.trips[id]);
      if (!old || changed.length > TRIP_FETCH_LIMIT) {
        fetches.trips = get('/trips');
      } else {
        const one = (id) =>
          api.get(`/trips/${id}`, { quiet: true }).then(
            (t) => [id, t],
            () => [id, null],
          );
        tripUpdates = Promise.all(changed.map(one));
      }
    }
    const keys = Object.keys(fetches);
    const values = await Promise.all(Object.values(fetches));
    keys.forEach((kind, i) => {
      this[STORE_KEY[kind]] = values[i];
    });

    if (tripUpdates) {
      const byIdNow = new Map(this.trips.filter((t) => t.id in rev.trips).map((t) => [t.id, t]));
      for (const [id, t] of await tripUpdates) {
        if (!t) {
          // Not fetched (deleted meanwhile, or the request failed): check it again next time.
          rev.trips[id] = -1;
          rev.revision = rev.kinds.trips = -1;
        } else if (!(byIdNow.get(id)?.version > t.version)) {
          // Skip if a local edit already put a newer copy in place while this was in flight.
          byIdNow.set(id, t);
        }
      }
      this.trips = [...byIdNow.values()].sort((a, b) =>
        a.display_name.localeCompare(b.display_name, undefined, { sensitivity: 'base' }),
      );
    }

    this.revisions = rev;
    this.revision = rev.revision;
    this.maps = {
      users: byId(this.users),
      categories: byId(this.categories),
      supplies: byId(this.supplies),
      sets: byId(this.sets),
      meals: byId(this.meals),
      trips: byId(this.trips),
    };
    if (this.currentUserId && !this.maps.users.has(this.currentUserId)) this.setCurrentUser(null, false);
    if (this.trip) this.trip = this.maps.trips.get(this.trip.id) ?? null;
    if (this.set) this.set = this.maps.sets.get(this.set.id) ?? null;
    this.emit();
  },

  // Called with the trip returned by any trip mutation, so the board updates immediately.
  setTrip(trip) {
    this.trip = trip;
    if (trip) {
      this.maps.trips.set(trip.id, trip);
      const i = this.trips.findIndex((t) => t.id === trip.id);
      if (i >= 0) this.trips[i] = trip;
    }
    this.emit();
  },

  openTrip(id) {
    this.trip = id ? this.maps.trips.get(id) ?? null : null;
    this.set = null;
    this._remember();
  },

  /** Open a standard set in the set editor; the board shows it instead of a trip. */
  openSet(id) {
    this.set = id ? this.maps.sets.get(id) ?? null : null;
    this.trip = null;
    this._remember();
  },

  _remember() {
    storage.set('openTripId', this.trip?.id ?? null);
    storage.set('openSetId', this.set?.id ?? null);
    const hash = this.trip ? `#/trip/${this.trip.id}` : this.set ? `#/set/${this.set.id}` : '#/';
    if (location.hash !== hash) history.replaceState(null, '', hash);
    this.emit();
  },

  // Called with the set returned by any set mutation, so the editor updates immediately.
  setSet(sset) {
    this.maps.sets.set(sset.id, sset);
    const i = this.sets.findIndex((x) => x.id === sset.id);
    if (i >= 0) this.sets[i] = sset;
    else this.sets.push(sset);
    if (this.set?.id === sset.id) this.set = sset;
    this.emit();
  },

  setCurrentUser(id, notify = true) {
    this.currentUserId = id || null;
    storage.set('currentUserId', this.currentUserId);
    if (notify) this.emit();
  },

  // --- Polling ---------------------------------------------------------------------
  // One request every few seconds while someone is using the page, slower when idle,
  // none while the tab is hidden, and backing off while the server is unreachable.

  async poll() {
    clearTimeout(this._pollTimer);
    this._pollTimer = null;
    if (document.hidden) return; // visibilitychange restarts polling
    if (!this._polling) {
      this._polling = true;
      try {
        await this.loadAll({ quiet: true });
        this._failures = 0;
      } catch {
        this._failures = (this._failures ?? 0) + 1;
      } finally {
        this._polling = false;
        this._lastPoll = Date.now();
      }
    }
    this._schedule();
  },

  _schedule() {
    clearTimeout(this._pollTimer);
    if (document.hidden) return;
    const idle = Date.now() - this._lastActivity > IDLE_AFTER_MS;
    let delay = idle ? IDLE_POLL_MS : POLL_MS;
    if (this._failures) delay = Math.min(POLL_MS * 2 ** this._failures, MAX_BACKOFF_MS);
    this._pollTimer = setTimeout(() => this.poll(), delay);
  },

  startPolling() {
    this._lastActivity = Date.now();
    this._lastPoll = Date.now();
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) clearTimeout(this._pollTimer);
      else this.poll();
    });
    // Coming back from idle: catch up right away instead of waiting out the slow interval.
    const onActivity = () => {
      const wasIdle = Date.now() - this._lastActivity > IDLE_AFTER_MS;
      this._lastActivity = Date.now();
      if (wasIdle && !this._failures && Date.now() - this._lastPoll > POLL_MS) this.poll();
      else if (wasIdle) this._schedule();
    };
    for (const type of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
      window.addEventListener(type, onActivity, { passive: true, capture: true });
    }
    window.addEventListener('focus', () => this.poll());
    window.addEventListener('online', () => {
      this._failures = 0;
      this.poll();
    });
    this._schedule();
  },
};

// --- Trip item arithmetic ----------------------------------------------------------
// An item needs `count` (or one per member when per_person); contributions say who
// brings how many, each with its own status and packed flag.

/** The items someone sees: everything shared, plus their own personal items. */
export const visibleItems = (trip, userId = store.currentUserId) =>
  trip.items.filter((i) => !i.personal_to || i.personal_to === userId);

/** Library supplies are shared, except someone's own (personal) ones, which only they see. */
export const canSeeSupply = (supply, userId = store.currentUserId) => !supply.personal_to || supply.personal_to === userId;
export const visibleSupplies = (userId = store.currentUserId) => store.supplies.filter((s) => canSeeSupply(s, userId));

/** The supply a typed name means: your own one first, then a shared one (live before archived). */
export function supplyByName(name) {
  const key = name.trim().toLowerCase();
  const hits = visibleSupplies().filter((s) => s.display_name.toLowerCase() === key);
  const rank = (s) => (s.archived ? 2 : 0) + (s.personal_to ? 0 : 1);
  return hits.sort((a, b) => rank(a) - rank(b))[0] ?? null;
}

export const target = (trip, item) => (item.per_person ? trip.member_ids.length : item.count);
export const covered = (item) => item.contributions.reduce((n, c) => n + c.count, 0);
export const isShort = (trip, item) => covered(item) < target(trip, item);
export const contributionOf = (item, userId) => item.contributions.find((c) => c.owner_id === userId) ?? null;

/** Fully packed: enough people claimed it and every claim is packed. */
export const isPacked = (trip, item) =>
  item.contributions.length > 0 && !isShort(trip, item) && item.contributions.every((c) => c.packed);

/** Members who haven't claimed their own one of a per-person item. */
export const openSlots = (trip, item) =>
  item.per_person ? trip.member_ids.filter((id) => !contributionOf(item, id)) : [];

// --- Meal planner days ---------------------------------------------------------------
// Meals sit in day slots by index (0 = first day). A trip with dates has one day per
// date; meal_days adds days beyond that (or sets the count for a trip without dates).

export const MEAL_SLOTS = [
  { key: 'breakfast', label: 'Breakfast', icon: 'bi-cup-hot' },
  { key: 'lunch', label: 'Lunch', icon: 'bi-sun' },
  { key: 'dinner', label: 'Dinner', icon: 'bi-moon-stars' },
];

const parseDate = (s) => {
  const [y, m, d] = s.split('-').map(Number);
  return new Date(y, m - 1, d);
};

/** Days the trip's dates span, or 0 without both dates. */
export function tripDateDays(trip) {
  if (!trip.start_date || !trip.end_date) return 0;
  const n = Math.round((parseDate(trip.end_date) - parseDate(trip.start_date)) / 86400000) + 1;
  return Math.max(0, n);
}

/** How many day columns the meal planner shows. */
export function mealDayCount(trip) {
  return Math.max(1, tripDateDays(trip), trip.meal_days || 0, ...trip.meals.map((m) => m.day + 1));
}

/** "Day 2", plus the date when the trip has a start date. */
export function mealDayLabel(trip, day, { short = false } = {}) {
  const label = `Day ${day + 1}`;
  if (!trip.start_date) return label;
  const d = parseDate(trip.start_date);
  d.setDate(d.getDate() + day);
  const date = d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
  return short ? `${label} (${date})` : `${label} · ${date}`;
}
