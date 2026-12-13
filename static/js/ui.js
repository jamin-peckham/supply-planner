// Small DOM helpers shared by every module.

const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ESCAPES[c]);
}

export function initials(name) {
  const parts = String(name || '?').trim().split(/\s+/);
  return ((parts[0]?.[0] || '') + (parts.length > 1 ? parts.at(-1)[0] : '')).toUpperCase() || '?';
}

const MAX_TOASTS = 4; // older ones are dropped so quick edits don't bury the screen

/**
 * Show a short message. `action` ({ label, run }) adds a button, e.g. Undo; such a
 * toast stays a little longer, and the button closes it.
 */
export function toast(message, variant = 'secondary', { action, delay } = {}) {
  const host = document.getElementById('toasts');
  const el = document.createElement('div');
  el.className = `toast align-items-center text-bg-${variant} border-0`;
  el.setAttribute('role', 'alert');
  const button = action ? `<button type="button" class="btn btn-sm btn-light toast-action my-auto">${esc(action.label)}</button>` : '';
  el.innerHTML = `<div class="d-flex"><div class="toast-body">${esc(message)}</div>${button}
    <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Close"></button></div>`;
  host.append(el);
  const t = bootstrap.Toast.getOrCreateInstance(el, { delay: delay ?? (action ? 8000 : 4000) });
  el.addEventListener('hidden.bs.toast', () => el.remove());
  el.querySelector('.toast-action')?.addEventListener('click', () => {
    t.hide();
    action.run();
  });
  const shown = [...host.querySelectorAll('.toast')];
  for (const old of shown.slice(0, Math.max(0, shown.length - MAX_TOASTS))) old.remove();
  t.show();
}

// Preferences: storage keeps them across visits, session only for this tab's session.
function prefs(area) {
  return {
    get(key, fallback = null) {
      try {
        const raw = area().getItem(`supply-planner:${key}`);
        return raw === null ? fallback : JSON.parse(raw);
      } catch {
        return fallback;
      }
    },
    set(key, value) {
      try {
        area().setItem(`supply-planner:${key}`, JSON.stringify(value));
      } catch {
        /* storage unavailable: preference just isn't remembered */
      }
    },
  };
}

export const storage = prefs(() => localStorage);
export const session = prefs(() => sessionStorage);
