// Trip notes: free-form text everyone on the trip shares (gate codes, directions, who's
// driving). The Notes tab shows a box to write a new note, then one card per note:
// pinned first, then newest first. Each card has pin, edit and delete buttons.
//
// The board re-renders whenever the trip changes (including other people's edits picked
// up by polling), so unsaved text lives here, not in the DOM: the new-note draft and the
// note being edited survive a re-render.
import { tripCall } from './actions.js';
import { confirmDialog } from './modals.js';
import { store } from './store.js';
import { esc, initials } from './ui.js';

let draft = ''; // the new note being written
let editing = null; // { id, text } while a note is being edited

/** Pinned notes first; within each group, newest first (the server stores them that way). */
export const sortedNotes = (trip) => [...(trip.notes ?? [])].sort((a, b) => b.pinned - a.pinned);

const RTF = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
const STEPS = [
  [60, 'second'],
  [60, 'minute'],
  [24, 'hour'],
  [7, 'day'],
  [4.35, 'week'],
  [12, 'month'],
  [Infinity, 'year'],
];

/** "just now", "5 minutes ago", "yesterday"… */
function ago(iso) {
  let n = (new Date(iso) - Date.now()) / 1000;
  if (Math.abs(n) < 45) return 'just now';
  for (const [size, unit] of STEPS) {
    if (Math.abs(n) < size) return RTF.format(Math.round(n), unit);
    n /= size;
  }
  return '';
}

const fullDate = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });

/** Escaped note text with web links made clickable. Line breaks are kept by CSS. */
function linkify(text) {
  return esc(text).replace(
    /\bhttps?:\/\/[^\s<]+[^\s<.,;:!?)\]'"&]/g,
    (url) => `<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`,
  );
}

function bylineHtml(note) {
  const who = note.by ? store.name('users', note.by) : null;
  const edited = note.updated_at
    ? ` · <span title="${esc(`Edited ${fullDate(note.updated_at)}${note.updated_by ? ` by ${store.name('users', note.updated_by)}` : ''}`)}">edited</span>`
    : '';
  return `${who ? `<span class="avatar${note.by === store.currentUserId ? ' is-me' : ''}">${esc(initials(who))}</span>` : '<span class="avatar avatar-none"><i class="bi bi-person"></i></span>'}
    <span class="note-meta"><span class="note-author">${esc(who ?? 'Someone')}</span>
    <span class="text-body-secondary"><span title="${esc(fullDate(note.created_at))}">${esc(ago(note.created_at))}</span>${edited}</span></span>`;
}

function noteHtml(note) {
  const isEditing = editing?.id === note.id;
  const pinLabel = note.pinned ? 'Unpin' : 'Pin to the top';
  const body = isEditing
    ? `<form class="note-form" data-act="note-save" data-focus-key="note-${note.id}">
        <textarea class="form-control form-control-sm" rows="3" maxlength="10000" aria-label="Edit note">${esc(editing.text)}</textarea>
        <div class="note-form-actions">
          <span class="small text-body-secondary me-auto d-none d-sm-inline">Ctrl+Enter to save · Esc to cancel</span>
          <button type="button" class="btn btn-sm btn-outline-secondary" data-act="note-cancel">Cancel</button>
          <button type="submit" class="btn btn-sm btn-primary">Save</button>
        </div>
      </form>`
    : `<div class="note-text">${linkify(note.text)}</div>`;
  return `<article class="card note-card${note.pinned ? ' is-pinned' : ''}" data-note-id="${note.id}">
    <div class="note-head">
      ${bylineHtml(note)}
      <button type="button" class="btn btn-icon note-pin${note.pinned ? ' active' : ''}" data-act="note-pin" aria-pressed="${note.pinned}" title="${pinLabel}" aria-label="${pinLabel}">
        <i class="bi ${note.pinned ? 'bi-pin-angle-fill' : 'bi-pin-angle'}"></i></button>
      ${isEditing ? '' : '<button type="button" class="btn btn-icon" data-act="note-edit" title="Edit" aria-label="Edit note"><i class="bi bi-pencil"></i></button>'}
      <button type="button" class="btn btn-icon" data-act="note-remove" title="Delete" aria-label="Delete note"><i class="bi bi-trash"></i></button>
    </div>
    ${body}
  </article>`;
}

function composerHtml() {
  return `<article class="card note-card note-new">
    <form class="note-form" data-act="note-add" data-focus-key="note-new">
      <textarea class="form-control form-control-sm" rows="3" maxlength="10000" placeholder="Add a note: gate codes, directions, who's driving…" aria-label="New note">${esc(draft)}</textarea>
      <div class="note-form-actions">
        <span class="small text-body-secondary me-auto d-none d-sm-inline">Everyone on the trip sees these · Ctrl+Enter</span>
        <button type="submit" class="btn btn-sm btn-primary"${draft.trim() ? '' : ' disabled'}><i class="bi bi-plus-lg"></i> Add note</button>
      </div>
    </form>
  </article>`;
}

/** The Notes tab. */
export function notesHtml(trip) {
  if (editing && !trip.notes?.some((n) => n.id === editing.id)) editing = null; // deleted elsewhere
  const notes = sortedNotes(trip);
  const empty = notes.length
    ? ''
    : `<div class="note-empty text-body-secondary"><i class="bi bi-journal-text"></i>
        <p class="mb-0">No notes yet. Jot down anything the group should know: addresses, check-in times, gate codes, plans.</p></div>`;
  return `<div class="board-grid note-grid">${composerHtml()}${notes.map(noteHtml).join('')}${empty}</div>`;
}

// --- Actions ------------------------------------------------------------------------

const notePath = (id = '') => `/notes${id ? `/${id}` : ''}`;
const by = () => store.currentUserId || null;

async function addNote(form) {
  const text = draft.trim();
  if (!text) return;
  // Clear the box first: the re-render that follows keeps whatever is in a focused box.
  draft = '';
  form.querySelector('textarea').value = '';
  form.querySelector('[type=submit]').disabled = true;
  try {
    await tripCall('post', notePath(), { text, by: by() });
  } catch {
    draft = text; // put it back so nothing is lost (the error was already shown)
    store.emit();
  }
}

async function saveEdit() {
  if (!editing) return;
  const text = editing.text.trim();
  if (!text) return removeNote(editing.id);
  const saving = editing;
  editing = null;
  try {
    await tripCall('patch', notePath(saving.id), { text, by: by() });
  } catch {
    editing = saving; // keep editing (the error was already shown)
    store.emit();
  }
}

async function removeNote(id) {
  const note = store.trip.notes.find((n) => n.id === id);
  const preview = note?.text.length > 60 ? `${note.text.slice(0, 60)}…` : note?.text;
  if (!(await confirmDialog(`Delete this note? “${preview}”`, { title: 'Delete note', confirmLabel: 'Delete' }))) return;
  if (editing?.id === id) editing = null;
  await tripCall('del', notePath(id));
}

function startEdit(id) {
  const note = store.trip.notes.find((n) => n.id === id);
  if (!note) return;
  editing = { id, text: note.text };
  store.emit();
  const box = document.querySelector(`[data-note-id="${id}"] textarea`);
  box?.focus();
  box?.setSelectionRange(box.value.length, box.value.length);
}

function cancelEdit() {
  editing = null;
  store.emit();
}

/** Handle this feature's data-act clicks. Returns false for anything else. */
export function handleNoteClick(act, el) {
  const id = el.closest('[data-note-id]')?.dataset.noteId;
  switch (act) {
    case 'note-pin': {
      const note = store.trip.notes.find((n) => n.id === id);
      if (note) tripCall('patch', notePath(id), { pinned: !note.pinned });
      return true;
    }
    case 'note-edit':
      startEdit(id);
      return true;
    case 'note-cancel':
      cancelEdit();
      return true;
    case 'note-remove':
      removeNote(id);
      return true;
    default:
      return false;
  }
}

/** Form submits (Add note / Save). Returns false for other forms. */
export function handleNoteSubmit(form) {
  if (form.dataset.act === 'note-add') addNote(form);
  else if (form.dataset.act === 'note-save') saveEdit();
  else return false;
  return true;
}

/** Keep drafts in sync with what's typed, so re-renders don't lose it. */
export function handleNoteInput(target) {
  const form = target.closest('.note-form');
  if (!form || !target.matches('textarea')) return false;
  if (form.dataset.act === 'note-add') {
    draft = target.value;
    form.querySelector('[type=submit]').disabled = !draft.trim();
  } else if (editing) {
    editing.text = target.value;
  }
  return true;
}

/** Ctrl/Cmd+Enter submits; Esc cancels an edit. Returns true when handled. */
export function handleNoteKey(e) {
  const form = e.target.closest?.('.note-form');
  if (!form) return false;
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    form.requestSubmit();
    return true;
  }
  if (e.key === 'Escape' && form.dataset.act === 'note-save') {
    e.preventDefault();
    cancelEdit();
    return true;
  }
  return false;
}
