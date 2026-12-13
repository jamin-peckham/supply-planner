// Entry point: wire modules together, load data, restore the open trip, start polling.
import { initBoard, renderBoard } from './board.js';
import { initContextMenu } from './contextMenu.js';
import { initSidebar, renderSidebar } from './sidebar.js';
import { store } from './store.js';
import { storage } from './ui.js';

const fromHash = (kind) => location.hash.match(new RegExp(`^#/${kind}/([\\w-]+)`))?.[1] ?? null;

/** Open what the URL names (a trip or a standard set), else what was open last time. */
function openFromHash({ fallback = false } = {}) {
  const setId = fromHash('set');
  if (setId) return store.openSet(setId);
  const tripId = fromHash('trip');
  if (tripId || !fallback) return store.openTrip(tripId);
  if (storage.get('openSetId')) return store.openSet(storage.get('openSetId'));
  store.openTrip(storage.get('openTripId'));
}

async function main() {
  initContextMenu();
  initSidebar();
  initBoard();
  store.subscribe(() => {
    renderSidebar();
    renderBoard();
  });

  await store.loadAll();
  openFromHash({ fallback: true });
  window.addEventListener('hashchange', () => openFromHash());
  store.startPolling();
}

main();
