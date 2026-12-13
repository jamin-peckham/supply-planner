// Modal dialogs: a generic form builder, a confirm dialog and an editor per object type.
import { api } from './api.js';
import { canSeeSupply, MEAL_SLOTS, mealDayCount, mealDayLabel, store, UNCATEGORIZED_ID } from './store.js';
import { esc, toast } from './ui.js';

let seq = 0;

function optionList(options, selected) {
  return options
    .map((o) => `<option value="${esc(o.value)}"${o.value === selected ? ' selected' : ''}>${esc(o.label)}</option>`)
    .join('');
}

function fieldHtml(f) {
  const id = `f${++seq}-${f.name}`;
  const req = f.required ? ' required' : '';
  const help = f.help ? `<div class="form-text">${esc(f.help)}</div>` : '';
  switch (f.type) {
    case 'checkbox':
      return `<div class="form-check mb-3"><input class="form-check-input" type="checkbox" id="${id}" name="${f.name}"${f.value ? ' checked' : ''}>
        <label class="form-check-label" for="${id}">${esc(f.label)}</label>${help}</div>`;
    case 'select':
      return `<div class="mb-3"><label class="form-label" for="${id}">${esc(f.label)}</label>
        <select class="form-select" id="${id}" name="${f.name}"${req}>${optionList(f.options, f.value ?? '')}</select>${help}</div>`;
    case 'textarea':
      return `<div class="mb-3"><label class="form-label" for="${id}">${esc(f.label)}</label>
        <textarea class="form-control" id="${id}" name="${f.name}" rows="2"${req}>${esc(f.value)}</textarea>${help}</div>`;
    case 'custom':
      return `<div class="mb-3" data-custom="${f.name}">${f.label ? `<div class="form-label">${esc(f.label)}</div>` : ''}${f.render()}</div>`;
    default: {
      const min = f.min !== undefined ? ` min="${f.min}"` : '';
      const ph = f.placeholder ? ` placeholder="${esc(f.placeholder)}"` : '';
      return `<div class="mb-3"><label class="form-label" for="${id}">${esc(f.label)}</label>
        <input class="form-control" type="${f.type || 'text'}" id="${id}" name="${f.name}" value="${esc(f.value)}"${min}${ph}${req}>${help}</div>`;
    }
  }
}

function readField(form, f) {
  if (f.type === 'custom') return f.read(form.querySelector(`[data-custom="${f.name}"]`));
  const el = form.elements[f.name];
  if (f.type === 'checkbox') return el.checked;
  if (f.type === 'number') return el.value === '' ? null : Number(el.value);
  if (f.type === 'date') return el.value || null;
  return el.value;
}

/**
 * Show a form in a modal. Resolves with onSubmit's result, or null if cancelled.
 * If onSubmit throws, the modal stays open so the user can correct the input.
 */
export function formModal({ title, fields, submitLabel = 'Save', size = '', danger = false, onSubmit }) {
  return new Promise((resolve) => {
    const host = document.getElementById('modalHost');
    const wrap = document.createElement('div');
    wrap.className = 'modal fade';
    wrap.tabIndex = -1;
    wrap.innerHTML = `
      <div class="modal-dialog modal-dialog-scrollable ${size}">
        <form class="modal-content" novalidate>
          <div class="modal-header"><h1 class="modal-title fs-5">${esc(title)}</h1>
            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>
          <div class="modal-body">${fields.map(fieldHtml).join('')}</div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">Cancel</button>
            <button type="submit" class="btn ${danger ? 'btn-danger' : 'btn-primary'}">${esc(submitLabel)}</button>
          </div>
        </form>
      </div>`;
    host.append(wrap);
    const form = wrap.querySelector('form');
    for (const f of fields) f.mount?.(form.querySelector(`[data-custom="${f.name}"]`));

    const modal = new bootstrap.Modal(wrap);
    let result = null;
    store.hold();
    wrap.addEventListener('shown.bs.modal', () => form.querySelector('input:not([type=checkbox]),select,textarea')?.focus());
    wrap.addEventListener('hidden.bs.modal', () => {
      modal.dispose();
      wrap.remove();
      store.release();
      resolve(result);
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (!form.checkValidity()) {
        form.classList.add('was-validated');
        return;
      }
      const values = Object.fromEntries(fields.map((f) => [f.name, readField(form, f)]));
      const btn = form.querySelector('[type=submit]');
      btn.disabled = true;
      try {
        result = onSubmit ? await onSubmit(values) : values;
        modal.hide();
      } catch {
        btn.disabled = false; // error already shown as a toast
      }
    });
    modal.show();
  });
}

export async function confirmDialog(message, { title = 'Are you sure?', confirmLabel = 'Remove', danger = true } = {}) {
  const ok = await formModal({
    title,
    submitLabel: confirmLabel,
    danger,
    fields: [{ name: 'msg', type: 'custom', render: () => `<p class="mb-0">${esc(message)}</p>`, read: () => true }],
  });
  return ok !== null;
}

const categoryOptions = () => store.categories.map((c) => ({ value: c.id, label: c.display_name }));

// --- Library editors ---------------------------------------------------------

export function editUser(user = null) {
  return formModal({
    title: user ? `Edit ${user.display_name}` : 'New user',
    submitLabel: user ? 'Save' : 'Create',
    fields: [
      { name: 'display_name', label: 'Display name', value: user?.display_name ?? '', required: true },
      { name: 'email', label: 'Email', type: 'email', value: user?.email ?? '' },
    ],
    onSubmit: (v) => (user ? api.patch(`/users/${user.id}`, v) : api.post('/users', v)),
  });
}

export function editCategory(category = null) {
  return formModal({
    title: category ? `Edit ${category.display_name}` : 'New category',
    submitLabel: category ? 'Save' : 'Create',
    fields: [
      { name: 'display_name', label: 'Name', value: category?.display_name ?? '', required: true },
      { name: 'description', label: 'Description', type: 'textarea', value: category?.description ?? '' },
    ],
    onSubmit: (v) => (category ? api.patch(`/categories/${category.id}`, v) : api.post('/categories', v)),
  });
}

export function editSupply(supply = null, preset = {}) {
  const me = store.currentUserId;
  const personal = !!supply?.personal_to;
  // Only its owner sees a personal supply, so the toggle is theirs (and needs "I am" picked).
  const canToggle = personal || !!me;
  return formModal({
    title: supply ? `Edit ${supply.display_name}` : 'New supply',
    submitLabel: supply ? 'Save' : 'Create',
    fields: [
      { name: 'display_name', label: 'Name', value: supply?.display_name ?? '', required: true },
      {
        name: 'default_category_id',
        label: 'Default category',
        type: 'select',
        options: categoryOptions(),
        value: supply?.default_category_id ?? preset.default_category_id ?? UNCATEGORIZED_ID,
        help: 'Used when the supply is added to a trip without picking a category.',
      },
      { name: 'default_count', label: 'Default count', type: 'number', min: 1, value: supply?.default_count ?? 1, required: true },
      {
        name: 'per_person',
        label: 'One per person',
        type: 'checkbox',
        value: supply?.per_person ?? false,
        help: 'Trips need one for every member, like a sleeping bag or headlamp.',
      },
      { name: 'notes', label: 'Notes', type: 'textarea', value: supply?.notes ?? '' },
      {
        name: 'expires_on',
        label: 'Stock expires on',
        type: 'date',
        value: supply?.expires_on ?? '',
        help: 'Optional, for things that go bad (sunscreen, batteries, first aid). It shows up under Restock 30 days ahead, and on trips that end after it.',
      },
      {
        name: 'running_low',
        label: 'Running low (needs restocking)',
        type: 'checkbox',
        value: !!supply?.restock,
        help: 'Puts it on the Restock list until someone marks it restocked.',
      },
      ...(canToggle
        ? [
            {
              name: 'personal',
              label: 'Just for me (nobody else sees it)',
              type: 'checkbox',
              value: personal,
              help: 'Hidden from everyone else’s library. On a trip it’s always your own item.',
            },
          ]
        : []),
    ],
    onSubmit: async ({ personal: wantPersonal, running_low: low, ...v }) => {
      if (canToggle && wantPersonal !== personal) v.personal_to = wantPersonal ? supply?.personal_to ?? me : null;
      if (v.personal_to) v.per_person = false;
      const saved = await (supply ? api.patch(`/supplies/${supply.id}`, v) : api.post('/supplies', v));
      if (low === !!saved.restock) return saved;
      return low ? api.put(`/supplies/${saved.id}/restock`, { by: me ?? null }) : api.del(`/supplies/${saved.id}/restock`);
    },
  });
}

function setSuppliesField(initial) {
  const used = (s) => initial.some((r) => r.supply_id === s.id);
  const supplies = store.supplies.filter((s) => (!s.archived && canSeeSupply(s)) || used(s));
  const row = (r = {}) => {
    const supplyId = r.supply_id ?? supplies[0]?.id ?? '';
    const catId = r.category_id ?? store.maps.supplies.get(supplyId)?.default_category_id ?? UNCATEGORIZED_ID;
    return `<div class="set-row d-flex gap-2 mb-2">
      <select class="form-select form-select-sm" data-k="supply_id" aria-label="Supply">${optionList(
        supplies.map((s) => ({ value: s.id, label: s.display_name })),
        supplyId,
      )}</select>
      <select class="form-select form-select-sm" data-k="category_id" aria-label="Category">${optionList(categoryOptions(), catId)}</select>
      <input class="form-control form-control-sm set-count" type="number" min="1" value="${r.count ?? 1}" data-k="count" aria-label="Count">
      <button type="button" class="btn btn-sm btn-outline-danger" data-remove-row aria-label="Remove row"><i class="bi bi-x-lg"></i></button>
    </div>`;
  };
  return {
    name: 'supplies',
    label: 'Supplies',
    type: 'custom',
    render: () =>
      supplies.length
        ? `<div class="set-rows">${initial.map(row).join('')}</div>
           <button type="button" class="btn btn-sm btn-outline-primary" data-add-row><i class="bi bi-plus-lg"></i> Add supply</button>`
        : '<p class="text-body-secondary small mb-0">Create some supplies first.</p>',
    mount(el) {
      el.addEventListener('click', (e) => {
        if (e.target.closest('[data-add-row]')) el.querySelector('.set-rows').insertAdjacentHTML('beforeend', row());
        e.target.closest('[data-remove-row]')?.closest('.set-row').remove();
      });
      el.addEventListener('change', (e) => {
        if (e.target.dataset.k !== 'supply_id') return;
        const cat = store.maps.supplies.get(e.target.value)?.default_category_id;
        if (cat) e.target.closest('.set-row').querySelector('[data-k=category_id]').value = cat;
      });
    },
    read: (el) =>
      [...el.querySelectorAll('.set-row')].map((r) => ({
        supply_id: r.querySelector('[data-k=supply_id]').value,
        category_id: r.querySelector('[data-k=category_id]').value,
        count: Math.max(1, Number(r.querySelector('[data-k=count]').value) || 1),
      })),
  };
}

function categoryChecklist(name, label, selected) {
  return {
    name,
    label,
    type: 'custom',
    render: () =>
      `<div class="check-list">${store.categories
        .map(
          (c) => `<div class="form-check"><input class="form-check-input" type="checkbox" value="${c.id}" id="cc-${c.id}"${
            selected.includes(c.id) ? ' checked' : ''
          }><label class="form-check-label" for="cc-${c.id}">${esc(c.display_name)}</label></div>`,
        )
        .join('')}</div>`,
    read: (el) => [...el.querySelectorAll('input:checked')].map((i) => i.value),
  };
}

export function editSet(set = null) {
  return formModal({
    title: set ? `Edit ${set.display_name}` : 'New standard set',
    submitLabel: set ? 'Save' : 'Create',
    size: 'modal-lg',
    fields: [
      { name: 'display_name', label: 'Name', value: set?.display_name ?? '', required: true },
      { name: 'description', label: 'Description', type: 'textarea', value: set?.description ?? '' },
      setSuppliesField(set?.supplies ?? []),
      categoryChecklist('category_ids', 'Categories (added to the trip even when empty)', set?.category_ids ?? []),
    ],
    onSubmit: (v) => (set ? api.patch(`/standard-sets/${set.id}`, v) : api.post('/standard-sets', v)),
  });
}

/** Ingredient rows: a name and an optional amount ("2 lb", "1 can"). */
function ingredientsField(initial) {
  const row = (r = {}) => `<div class="set-row ingredient-row d-flex gap-2 mb-2">
      <input class="form-control form-control-sm" data-k="name" value="${esc(r.name ?? '')}" placeholder="Ingredient, e.g. Eggs" aria-label="Ingredient">
      <input class="form-control form-control-sm ingredient-amount-input" data-k="amount" value="${esc(r.amount ?? '')}" placeholder="Amount" aria-label="Amount">
      <button type="button" class="btn btn-sm btn-outline-danger" data-remove-row aria-label="Remove ingredient"><i class="bi bi-x-lg"></i></button>
    </div>`;
  return {
    name: 'ingredients',
    label: 'Ingredients',
    type: 'custom',
    // Start with a blank row so a new meal's first ingredient can be typed straight away.
    render: () => `<div class="set-rows">${(initial.length ? initial : [{}]).map(row).join('')}</div>
      <button type="button" class="btn btn-sm btn-outline-primary" data-add-row><i class="bi bi-plus-lg"></i> Add ingredient</button>`,
    mount(el) {
      const addRow = () => {
        el.querySelector('.set-rows').insertAdjacentHTML('beforeend', row());
        el.querySelector('.ingredient-row:last-child [data-k=name]').focus();
      };
      el.addEventListener('click', (e) => {
        if (e.target.closest('[data-add-row]')) addRow();
        e.target.closest('[data-remove-row]')?.closest('.set-row').remove();
      });
      // Quick entry: Enter in an ingredient row moves on to the next row's name, adding
      // a fresh row after the last one. Enter on an empty last row saves the meal.
      el.addEventListener('keydown', (e) => {
        const current = e.target.closest('.ingredient-row');
        if (e.key !== 'Enter' || e.isComposing || !current) return;
        const next = current.nextElementSibling;
        if (!next && !current.querySelector('[data-k=name]').value.trim()) return; // let the form submit
        e.preventDefault();
        if (next) next.querySelector('[data-k=name]').focus();
        else addRow();
      });
    },
    read: (el) =>
      [...el.querySelectorAll('.ingredient-row')]
        .map((r) => ({ name: r.querySelector('[data-k=name]').value.trim(), amount: r.querySelector('[data-k=amount]').value.trim() }))
        .filter((x) => x.name),
  };
}

export function editMeal(meal = null) {
  return formModal({
    title: meal ? `Edit ${meal.display_name}` : 'New meal',
    submitLabel: meal ? 'Save' : 'Create',
    size: 'modal-lg',
    fields: [
      { name: 'display_name', label: 'Name', value: meal?.display_name ?? '', required: true, placeholder: 'e.g. Pancakes' },
      { name: 'description', label: 'Notes', type: 'textarea', value: meal?.description ?? '' },
      ingredientsField(meal?.ingredients ?? []),
    ],
    onSubmit: (v) => (meal ? api.patch(`/meals/${meal.id}`, v) : api.post('/meals', v)),
  });
}

const dayOptions = (trip, extra = 0) =>
  Array.from({ length: mealDayCount(trip) + extra }, (_, d) => ({ value: String(d), label: mealDayLabel(trip, d, { short: true }) }));
const slotOptions = () => MEAL_SLOTS.map((s) => ({ value: s.key, label: s.label }));

/** Ask which day and meal to put something in. Resolves { day, slot } or null. */
export function pickMealSlot(trip, what, { title, day = 0, slot = 'dinner', submitLabel = 'Add' } = {}) {
  return formModal({
    title: title ?? `Add “${what}” to…`,
    submitLabel,
    fields: [
      { name: 'day', label: 'Day', type: 'select', options: dayOptions(trip, 1), value: String(day) },
      { name: 'slot', label: 'Meal', type: 'select', options: slotOptions(), value: slot },
    ],
    onSubmit: (v) => ({ day: Number(v.day), slot: v.slot }),
  });
}

/** Trip members first, then everyone else (who joins the trip when picked). */
const people = (trip) => [
  ...trip.member_ids.filter((id) => store.maps.users.has(id)).map((id) => ({ value: id, label: store.name('users', id) })),
  ...store.users.filter((u) => !trip.member_ids.includes(u.id)).map((u) => ({ value: u.id, label: `${u.display_name} (joins the trip)` })),
];

/** Choose a library meal or name a new one for a day slot. Resolves the request body or null. */
export function chooseMeal(trip, day, slot) {
  const options = store.meals.map((m) => ({ value: m.id, label: `${m.display_name}${m.ingredients.length ? ` (${m.ingredients.length} ingredients)` : ''}` }));
  const slotLabel = MEAL_SLOTS.find((s) => s.key === slot)?.label ?? slot;
  return formModal({
    title: `${slotLabel}, ${mealDayLabel(trip, day)}`,
    submitLabel: 'Add meal',
    fields: [
      ...(options.length
        ? [{ name: 'meal_id', label: 'From the library', type: 'select', options: [{ value: '', label: '—' }, ...options], help: 'Its ingredients come along.' }]
        : []),
      { name: 'new_name', label: options.length ? '…or a new meal' : 'New meal', placeholder: 'e.g. Chili', help: 'Saved to the library so you can reuse it.' },
      {
        name: 'owner_id',
        label: 'Owner',
        type: 'select',
        options: [{ value: '', label: '— nobody yet —' }, ...people(trip)],
        value: store.currentUserId ?? '',
        help: 'Who is in charge of this meal. They can take on its unclaimed ingredients in one tap.',
      },
    ],
    onSubmit: (v) => {
      const owner_id = v.owner_id || null;
      if (v.meal_id) return { meal_id: v.meal_id, day, slot, owner_id };
      if (v.new_name?.trim()) return { new_name: v.new_name.trim(), day, slot, owner_id };
      toast('Pick a meal or type a name.', 'warning');
      throw new Error('no meal');
    },
  });
}

export function editTrip(trip = null) {
  const fields = [
    { name: 'display_name', label: 'Trip name', value: trip?.display_name ?? '', required: true },
    { name: 'description', label: 'Description', type: 'textarea', value: trip?.description ?? '' },
    { name: 'start_date', label: 'Start date', type: 'date', value: trip?.start_date ?? '' },
    { name: 'end_date', label: 'End date', type: 'date', value: trip?.end_date ?? '' },
  ];
  if (!trip && store.currentUserId) {
    fields.push({ name: 'join', label: `Add me (${store.name('users', store.currentUserId)}) as a member`, type: 'checkbox', value: true });
  }
  return formModal({
    title: trip ? `Edit ${trip.display_name}` : 'New trip',
    submitLabel: trip ? 'Save' : 'Create',
    fields,
    onSubmit: ({ join, ...v }) =>
      trip ? api.patch(`/trips/${trip.id}`, v) : api.post('/trips', { ...v, member_ids: join ? [store.currentUserId] : [] }),
  });
}

export function cloneTrip(trip) {
  return formModal({
    title: `New trip from “${trip.display_name}”`,
    submitLabel: 'Create trip',
    fields: [
      { name: 'display_name', label: 'New trip name', value: `${trip.display_name} (copy)`, required: true },
      { name: 'keep_members', label: 'Keep members', type: 'checkbox', value: true },
      { name: 'keep_owners', label: 'Keep who brings what (requires keeping members)', type: 'checkbox', value: false },
      { name: 'reset_status_to_needed', label: 'Reset kept claims to “still to get”', type: 'checkbox', value: false },
    ],
    onSubmit: (v) => api.post(`/trips/${trip.id}/clone`, v),
  });
}

export function setFromTrip(trip) {
  return formModal({
    title: 'Save as standard set',
    submitLabel: 'Save set',
    fields: [{ name: 'display_name', label: 'Set name', value: `${trip.display_name} set`, required: true }],
    onSubmit: (v) => api.post(`/standard-sets/from-trip/${trip.id}?display_name=${encodeURIComponent(v.display_name)}`),
  });
}

/** One row per person bringing the item: who, how many, still to get / has it, packed. */
function contributionsField(trip, initial) {
  const userIds = new Set(store.users.map((u) => u.id));
  // Members first, then everyone else (who joins the trip when picked).
  const people = [...trip.member_ids.filter((id) => userIds.has(id)), ...store.users.map((u) => u.id).filter((id) => !trip.member_ids.includes(id))];
  const options = people.map((id) => ({ value: id, label: store.name('users', id) }));
  const row = (c = {}) => {
    const id = `f${++seq}-packed`;
    return `<div class="set-row contrib-row d-flex gap-2 mb-2 align-items-center">
      <select class="form-select form-select-sm" data-k="owner_id" aria-label="Person">${optionList(options, c.owner_id ?? '')}</select>
      <input class="form-control form-control-sm set-count" type="number" min="1" value="${c.count ?? 1}" data-k="count" aria-label="How many">
      <select class="form-select form-select-sm contrib-status" data-k="status" aria-label="Status">${optionList(
        [
          { value: 'needed', label: 'To get' },
          { value: 'owned', label: 'Has it' },
        ],
        c.status ?? 'needed',
      )}</select>
      <div class="form-check mb-0 text-nowrap"><input class="form-check-input" type="checkbox" data-k="packed" id="${id}"${c.packed ? ' checked' : ''}>
        <label class="form-check-label small" for="${id}">Packed</label></div>
      <button type="button" class="btn btn-sm btn-outline-danger" data-remove-row aria-label="Remove"><i class="bi bi-x-lg"></i></button>
    </div>`;
  };
  return {
    name: 'contributions',
    label: 'Who’s bringing it',
    type: 'custom',
    render: () =>
      options.length
        ? `<div class="set-rows">${initial.map(row).join('')}</div>
           <button type="button" class="btn btn-sm btn-outline-primary" data-add-row><i class="bi bi-person-plus"></i> Add person</button>`
        : '<p class="text-body-secondary small mb-0">Add some users first.</p>',
    mount(el) {
      el.addEventListener('click', (e) => {
        if (e.target.closest('[data-add-row]')) {
          // Default the new row to someone who isn't bringing it yet.
          const taken = new Set([...el.querySelectorAll('[data-k=owner_id]')].map((s) => s.value));
          el.querySelector('.set-rows').insertAdjacentHTML('beforeend', row({ owner_id: people.find((id) => !taken.has(id)) }));
        }
        e.target.closest('[data-remove-row]')?.closest('.set-row').remove();
      });
    },
    read: (el) =>
      [...el.querySelectorAll('.contrib-row')].map((r) => ({
        owner_id: r.querySelector('[data-k=owner_id]').value,
        count: Math.max(1, Number(r.querySelector('[data-k=count]').value) || 1),
        status: r.querySelector('[data-k=status]').value,
        packed: r.querySelector('[data-k=packed]').checked,
      })),
  };
}

export function editItem(trip, item) {
  const members = trip.member_ids.length;
  const me = store.currentUserId;
  const personal = !!item.personal_to;
  // Only an item nobody else is bringing can be made yours alone.
  const canBePersonal = personal || (me && item.contributions.every((c) => c.owner_id === me));
  return formModal({
    title: store.name('supplies', item.supply_id),
    size: personal ? undefined : 'modal-lg',
    fields: [
      { name: 'count', label: personal ? 'How many you’re bringing' : 'How many are needed', type: 'number', min: 1, value: item.count, required: true },
      ...(canBePersonal ? [{ name: 'personal', label: 'Just for me (nobody else sees it)', type: 'checkbox', value: personal }] : []),
      // A personal item is always one person's, with a fixed count.
      ...(personal
        ? []
        : [
            {
              name: 'per_person',
              label: `One per person instead (${members} member${members === 1 ? '' : 's'})`,
              type: 'checkbox',
              value: item.per_person,
            },
            contributionsField(trip, item.contributions),
          ]),
      { name: 'category_id', label: 'Category', type: 'select', options: categoryOptions(), value: item.category_id },
      { name: 'notes', label: 'Notes', type: 'textarea', value: item.notes ?? '' },
    ],
    onSubmit: ({ personal: wantPersonal, ...v }) => {
      if (canBePersonal && wantPersonal !== personal) v.personal_to = wantPersonal ? item.personal_to ?? me : null;
      return api.patch(`/trips/${trip.id}/items/${item.id}`, v);
    },
  });
}
