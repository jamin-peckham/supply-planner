// Replenishment: library supplies flagged as running low, or whose stock expires.
// Shared by the sidebar's Restock section, the board's item flags and the menus.
// Mirrors services.restock_list: a supply is due when flagged ("low") or when its expiry
// date falls on or before the day it must last until (today, or the open trip's last day).
import { api } from './api.js';
import { formModal } from './modals.js';
import { store, visibleSupplies } from './store.js';
import { esc, toast } from './ui.js';

export const EXPIRING_SOON_DAYS = 30;

const iso = (d) => d.toLocaleDateString('en-CA'); // YYYY-MM-DD in local time
export const todayIso = () => iso(new Date());
const daysBetween = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / 86_400_000);

/** The day stock has to last until: the trip's last day if later than today, else today. */
export function restockDate(trip) {
  const today = todayIso();
  const last = trip?.end_date || trip?.start_date;
  return last && last > today ? last : today;
}

/** 'low' (flagged), 'expired' (by `on`), 'expiring' (within the soon window) or null. */
export function restockReason(supply, on = todayIso()) {
  if (!supply) return null;
  if (supply.restock) return 'low';
  if (!supply.expires_on) return null;
  if (supply.expires_on <= on) return 'expired';
  return daysBetween(on, supply.expires_on) <= EXPIRING_SOON_DAYS ? 'expiring' : null;
}

export function formatDay(isoDate) {
  const [y, m, d] = isoDate.split('-').map(Number);
  const date = new Date(y, m - 1, d);
  const sameYear = y === new Date().getFullYear();
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', ...(sameYear ? {} : { year: 'numeric' }) });
}

/** One line on why a supply is on the restock list. */
export function restockText(supply, reason = restockReason(supply)) {
  if (reason === 'low') {
    const by = supply.restock.by ? store.name('users', supply.restock.by) : '';
    return ['Running low', supply.restock.note, by && `flagged by ${by}`].filter(Boolean).join(' · ');
  }
  if (!supply.expires_on) return '';
  const day = formatDay(supply.expires_on);
  if (supply.expires_on <= todayIso()) return `Expired ${day}`;
  return reason === 'expired' ? `Expires ${day}, before the trip ends` : `Expires ${day}`;
}

/** Library supplies the current user sees that need restocking (due first, then expiring soon). */
export function restockList() {
  const on = todayIso();
  const rank = { low: 0, expired: 0, expiring: 1 };
  return visibleSupplies()
    .filter((s) => !s.archived)
    .map((s) => ({ supply: s, reason: restockReason(s, on) }))
    .filter((x) => x.reason)
    .sort(
      (a, b) =>
        rank[a.reason] - rank[b.reason] ||
        (a.supply.expires_on ?? '9999').localeCompare(b.supply.expires_on ?? '9999') ||
        a.supply.display_name.localeCompare(b.supply.display_name),
    );
}

/** A warning icon on a trip item whose supply needs restocking before (or during) the trip. */
export function restockFlagHtml(trip, item) {
  const supply = store.maps.supplies.get(item.supply_id);
  const reason = restockReason(supply, restockDate(trip));
  if (!reason) return '';
  const title = `Restock: ${restockText(supply, reason)}`;
  const icon = reason === 'expiring' ? 'bi-hourglass-split' : 'bi-arrow-repeat';
  return `<i class="bi ${icon} restock-flag restock-${reason}" title="${esc(title)}" aria-label="${esc(title)}"></i>`;
}

// --- Actions -----------------------------------------------------------------

export async function flagLow(supply) {
  await api.put(`/supplies/${supply.id}/restock`, { by: store.currentUserId ?? null });
  await store.loadAll();
  toast(`${supply.display_name} is on the restock list.`, 'secondary', {
    action: {
      label: 'Undo',
      run: async () => {
        await api.del(`/supplies/${supply.id}/restock`);
        await store.loadAll();
      },
    },
  });
}

export async function unflag(supply) {
  await api.del(`/supplies/${supply.id}/restock`);
  await store.loadAll();
}

/** Fresh stock is in. A supply that tracks an expiry date asks for the new one. */
export async function markRestocked(supply) {
  let body = {};
  if (supply.expires_on) {
    const values = await formModal({
      title: `Restocked ${supply.display_name}`,
      submitLabel: 'Restocked',
      fields: [
        {
          name: 'expires_on',
          label: 'New expiry date',
          type: 'date',
          value: '',
          help: `The old stock ${supply.expires_on <= todayIso() ? 'expired' : 'expires'} ${formatDay(supply.expires_on)}. Leave empty if the new stock has no date.`,
        },
      ],
    });
    if (!values) return;
    body = { expires_on: values.expires_on };
  }
  await api.post(`/supplies/${supply.id}/restocked`, body);
  await store.loadAll();
  toast(`${supply.display_name} restocked.`, 'success');
}

/** Menu entries for a supply: flag it, or mark it restocked / take the flag off. */
export function restockMenuItems(supply) {
  if (!supply) return [];
  const reason = restockReason(supply);
  const items = [];
  if (reason) items.push({ label: 'Restocked…', icon: 'bi-check2-circle', action: () => markRestocked(supply) });
  items.push(
    supply.restock
      ? { label: 'Not running low', icon: 'bi-x-circle', action: () => unflag(supply) }
      : { label: 'Running low', icon: 'bi-arrow-repeat', action: () => flagLow(supply) },
  );
  return items;
}

// --- Sidebar section -----------------------------------------------------------

export function restockEntriesHtml(q) {
  const rows = restockList().filter(({ supply }) => !q || supply.display_name.toLowerCase().includes(q));
  return rows
    .map(
      ({ supply, reason }) => `<li class="lib-entry restock-entry restock-${reason}" tabindex="0" draggable="true"
        data-drag-type="supply" data-drag-id="${supply.id}" data-drag-name="${esc(supply.display_name)}">
      <div class="lib-entry-text">
        <span class="lib-entry-name"><i class="bi ${reason === 'expiring' ? 'bi-hourglass-split' : 'bi-arrow-repeat'} restock-flag restock-${reason}" aria-hidden="true"></i> ${esc(
          supply.display_name,
        )}${supply.personal_to ? ' <i class="bi bi-lock-fill item-personal" title="Just for you" aria-label="Just for you"></i>' : ''}</span>
        <small class="lib-entry-sub">${esc(restockText(supply, reason))}</small>
      </div>
      <button type="button" class="btn btn-icon" data-act="restocked" title="Mark restocked" aria-label="Mark ${esc(supply.display_name)} restocked">
        <i class="bi bi-check2-circle"></i></button>
    </li>`,
    )
    .join('');
}
