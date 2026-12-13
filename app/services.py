"""Business rules: validation, cascades and trip composition.

Every public function takes the Database lock, so each call is atomic with
respect to other requests. Objects are deep-copied before mutation so a failed
write never leaves the in-memory cache half-updated.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

from pydantic import BaseModel

from .models import (
    UNCATEGORIZED_ID,
    Category,
    CloneIn,
    Contribution,
    ContributionPatch,
    Forgotten,
    ForgottenIn,
    ItemIn,
    ItemMoveIn,
    IngredientIn,
    IngredientPatch,
    ItemPatch,
    Meal,
    MealIn,
    MealIngredient,
    REMOVALS_KEPT,
    Removal,
    Restock,
    RestockedIn,
    RestockIn,
    NoteIn,
    NotePatch,
    SetEntryRef,
    SetMoveIn,
    SetSupply,
    SetSupplyCountIn,
    SetSupplyIn,
    StandardSet,
    StandardSetIn,
    Status,
    Supply,
    SupplyIn,
    Trip,
    TripIn,
    TripIngredient,
    TripItem,
    TripMeal,
    TripMealIn,
    TripMealPatch,
    TripNote,
    User,
    new_id,
    utc_now,
)
from .storage import Database, Repository


class NotFound(Exception):
    pass


class Invalid(Exception):
    pass


def _require[T: BaseModel](repo: Repository[T], obj_id: str | None, label: str) -> T:
    obj = repo.get(obj_id) if obj_id else None
    if obj is None:
        raise NotFound(f"{label} not found: {obj_id}")
    return obj


def _patch[T: BaseModel](repo: Repository[T], obj_id: str, label: str, patch: BaseModel) -> T:
    obj = _require(repo, obj_id, label)
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
    updated = obj.model_validate(obj.model_dump() | changes)
    return repo.save(updated)


def _find_by_name[T: BaseModel](repo: Repository[T], name: str) -> T | None:
    key = name.strip().casefold()
    return next((o for o in repo.all() if o.display_name.casefold() == key), None)


# --- Users -------------------------------------------------------------------


def create_user(db: Database, display_name: str, email: str = "") -> User:
    with db.lock:
        return db.users.save(User(display_name=display_name, email=email))


def update_user(db: Database, user_id: str, patch: BaseModel) -> User:
    with db.lock:
        return _patch(db.users, user_id, "User", patch)


def delete_user(db: Database, user_id: str) -> None:
    """Remove the user and clear them from every trip (membership and ownership)."""
    with db.lock:
        _require(db.users, user_id, "User")
        for trip in db.trips.all():
            if (
                user_id in trip.member_ids
                or any(i.contribution(user_id) or i.personal_to == user_id for i in trip.items)
                or any(f.by == user_id for f in trip.forgotten)
                or any(m.owner_id == user_id for m in trip.meals)
                or any(user_id in (n.by, n.updated_by) for n in trip.notes)
            ):
                _mutate_trip(db, trip.id, lambda t: _drop_user_from_trip(t, user_id))
        for supply in db.supplies.all():
            if supply.personal_to == user_id:  # nobody else could see or use it
                delete_supply(db, supply.id)
        db.users.delete(user_id)


def _drop_user_from_trip(trip: Trip, user_id: str) -> None:
    trip.member_ids = [m for m in trip.member_ids if m != user_id]
    trip.items = [i for i in trip.items if i.personal_to != user_id]  # their own items leave with them
    for item in trip.items:
        item.contributions = [c for c in item.contributions if c.owner_id != user_id]
    for f in trip.forgotten:
        if f.by == user_id:
            f.by = None
    for meal in trip.meals:
        if meal.owner_id == user_id:
            meal.owner_id = None
    for note in trip.notes:  # the note stays; it just loses its byline
        if note.by == user_id:
            note.by = None
        if note.updated_by == user_id:
            note.updated_by = None


# --- Categories --------------------------------------------------------------


def create_category(db: Database, display_name: str, description: str = "") -> Category:
    with db.lock:
        return db.categories.save(Category(display_name=display_name, description=description))


def find_or_create_category(db: Database, name: str) -> Category:
    with db.lock:
        return _find_by_name(db.categories, name) or create_category(db, name)


def update_category(db: Database, category_id: str, patch: BaseModel) -> Category:
    with db.lock:
        return _patch(db.categories, category_id, "Category", patch)


def _replace_category(ids: list[str], old: str, new: str) -> list[str]:
    out: list[str] = []
    for cid in ids:
        cid = new if cid == old else cid
        if cid not in out:
            out.append(cid)
    return out


def delete_category(db: Database, category_id: str) -> None:
    """Delete a category; everything that used it falls back to Uncategorized."""
    with db.lock:
        category = _require(db.categories, category_id, "Category")
        if category.builtin:
            raise Invalid("The built-in Uncategorized category cannot be deleted")

        for supply in db.supplies.all():
            if supply.default_category_id == category_id:
                db.supplies.save(supply.model_copy(update={"default_category_id": UNCATEGORIZED_ID}))

        for sset in db.standard_sets.all():
            if category_id in sset.category_ids or any(s.category_id == category_id for s in sset.supplies):
                sset = sset.model_copy(deep=True)
                sset.category_ids = _replace_category(sset.category_ids, category_id, UNCATEGORIZED_ID)
                for s in sset.supplies:
                    if s.category_id == category_id:
                        s.category_id = UNCATEGORIZED_ID
                if any(s.category_id == UNCATEGORIZED_ID for s in sset.supplies) and UNCATEGORIZED_ID not in sset.category_ids:
                    sset.category_ids.append(UNCATEGORIZED_ID)
                db.standard_sets.save(sset)

        def move_to_uncategorized(trip: Trip) -> None:
            had_items = False
            for item in trip.items:
                if item.category_id == category_id:
                    item.category_id = UNCATEGORIZED_ID
                    had_items = True
            trip.category_ids = _replace_category(trip.category_ids, category_id, UNCATEGORIZED_ID)
            if had_items and UNCATEGORIZED_ID not in trip.category_ids:
                trip.category_ids.append(UNCATEGORIZED_ID)

        for trip in db.trips.all():
            if category_id in trip.category_ids or any(i.category_id == category_id for i in trip.items):
                _mutate_trip(db, trip.id, move_to_uncategorized)

        db.categories.delete(category_id)


# --- Supplies ----------------------------------------------------------------


def visible_to(supply: Supply, viewer_id: str | None) -> bool:
    """Shared supplies are everyone's; a personal one only shows up for its owner."""
    return not supply.personal_to or supply.personal_to == viewer_id


def create_supply(db: Database, body: SupplyIn) -> Supply:
    with db.lock:
        _require(db.categories, body.default_category_id, "Category")
        if body.personal_to:
            _require(db.users, body.personal_to, "User")
        return db.supplies.save(Supply(**body.model_dump()))


def find_or_create_supply(
    db: Database, name: str, category_id: str | None, viewer_id: str | None = None, personal: bool = False
) -> Supply:
    """Reuse a library supply by (case-insensitive) name, un-archiving it if needed.

    Only supplies `viewer_id` can see are reused: someone else's personal supply of the
    same name is left alone. A new supply is the viewer's own when `personal` is set.
    """
    with db.lock:
        key = name.strip().casefold()
        named = [s for s in db.supplies.all() if s.display_name.casefold() == key and visible_to(s, viewer_id)]
        # Prefer the viewer's own supply over a shared one of the same name.
        existing = next((s for s in named if s.personal_to), None) or next(iter(named), None)
        if existing:
            if existing.archived:
                existing = db.supplies.save(existing.model_copy(update={"archived": False}))
            return existing
        return create_supply(
            db,
            SupplyIn(
                display_name=name,
                default_category_id=category_id or UNCATEGORIZED_ID,
                personal_to=viewer_id if personal else None,
            ),
        )


def update_supply(db: Database, supply_id: str, patch: BaseModel) -> Supply:
    """Edit a supply. `personal_to` makes it someone's own (null shares it again).

    Trips that already have the supply keep their items as they are.
    """
    with db.lock:
        if getattr(patch, "default_category_id", None):
            _require(db.categories, patch.default_category_id, "Category")
        if "personal_to" in patch.model_fields_set:
            supply = _require(db.supplies, supply_id, "Supply")
            if patch.personal_to:
                _require(db.users, patch.personal_to, "User")
            db.supplies.save(supply.model_copy(update={"personal_to": patch.personal_to or None}))
        if "expires_on" in patch.model_fields_set:  # null clears it, which _patch would skip
            supply = _require(db.supplies, supply_id, "Supply")
            db.supplies.save(supply.model_copy(update={"expires_on": patch.expires_on}))
        return _patch(db.supplies, supply_id, "Supply", patch)


def supply_in_use(db: Database, supply_id: str) -> bool:
    return any(
        i.supply_id == supply_id for t in db.trips.all() for i in [*t.items, *t.forgotten]
    ) or any(
        s.supply_id == supply_id for ss in db.standard_sets.all() for s in ss.supplies
    )


def delete_supply(db: Database, supply_id: str) -> dict[str, bool]:
    """Hard-delete an unused supply; archive one that trips or sets still reference."""
    with db.lock:
        supply = _require(db.supplies, supply_id, "Supply")
        if supply_in_use(db, supply_id):
            db.supplies.save(supply.model_copy(update={"archived": True}))
            return {"archived": True, "deleted": False}
        db.supplies.delete(supply_id)
        return {"archived": False, "deleted": True}


# --- Replenishment -------------------------------------------------------------

EXPIRING_SOON_DAYS = 30  # expiry dates this close show up as "expiring soon"


def restock_date(trip: Trip | None, today: date | None = None) -> date:
    """The day stock has to last until: the trip's last day (if later than today), else today."""
    today = today or date.today()
    last = (trip.end_date or trip.start_date) if trip else None
    return max(today, last) if last else today


def restock_reason(supply: Supply, on: date) -> str | None:
    """Why a supply needs restocking by `on`: "low" (flagged), "expired", or None."""
    if supply.restock is not None:
        return "low"
    if supply.expires_on and supply.expires_on <= on:
        return "expired"
    return None


def restock_list(
    db: Database, viewer_id: str | None = None, trip_id: str | None = None, soon_days: int = EXPIRING_SOON_DAYS
) -> list[tuple[Supply, str]]:
    """Supplies to restock, as (supply, reason): flagged "low", "expired" by the restock date,
    or "expiring" within `soon_days` after it. With a trip, only supplies on that trip, and
    the restock date is the trip's last day. Archived supplies and other people's personal
    supplies (when viewer_id is given) are left out. Due ones come first, soonest expiry first.
    """
    trip = _require(db.trips, trip_id, "Trip") if trip_id else None
    on = restock_date(trip)
    on_trip = {i.supply_id for i in trip.items if not i.personal_to or viewer_id is None or i.personal_to == viewer_id} if trip else None
    out: list[tuple[Supply, str]] = []
    for s in db.supplies.all():
        if s.archived or (viewer_id is not None and not visible_to(s, viewer_id)):
            continue
        if on_trip is not None and s.id not in on_trip:
            continue
        reason = restock_reason(s, on)
        if reason is None and s.expires_on and (s.expires_on - on).days <= soon_days:
            reason = "expiring"
        if reason:
            out.append((s, reason))
    order = {"low": 0, "expired": 0, "expiring": 1}
    return sorted(out, key=lambda x: (order[x[1]], x[0].expires_on or date.max, x[0].display_name.casefold()))


def flag_restock(db: Database, supply_id: str, body: RestockIn) -> Supply:
    """Mark a supply as running low / used up. Flagging again updates the note."""
    with db.lock:
        supply = _require(db.supplies, supply_id, "Supply")
        if body.by:
            _require(db.users, body.by, "User")
        return db.supplies.save(supply.model_copy(update={"restock": Restock(note=body.note.strip(), by=body.by)}))


def unflag_restock(db: Database, supply_id: str) -> Supply:
    """Take the running-low flag off without restocking (it was flagged by mistake)."""
    with db.lock:
        supply = _require(db.supplies, supply_id, "Supply")
        return db.supplies.save(supply.model_copy(update={"restock": None}))


def mark_restocked(db: Database, supply_id: str, body: RestockedIn | None = None, today: date | None = None) -> Supply:
    """Fresh stock is in: clear the flag and set the new expiry date.

    Without an expiry date in `body`, a date that has already passed is cleared (it was the
    old stock's) and a future one is kept.
    """
    body = body or RestockedIn()
    today = today or date.today()
    with db.lock:
        supply = _require(db.supplies, supply_id, "Supply")
        if "expires_on" in body.model_fields_set:
            expires = body.expires_on
        else:
            expires = supply.expires_on if supply.expires_on and supply.expires_on > today else None
        return db.supplies.save(supply.model_copy(update={"restock": None, "expires_on": expires}))


# --- Standard sets -----------------------------------------------------------


def _validate_set(db: Database, category_ids: list[str], supplies: list[SetSupply]) -> None:
    for cid in category_ids:
        _require(db.categories, cid, "Category")
    for s in supplies:
        _require(db.supplies, s.supply_id, "Supply")
        _require(db.categories, s.category_id, "Category")


def _normalize_set(sset: StandardSet) -> StandardSet:
    for s in sset.supplies:
        if s.category_id not in sset.category_ids:
            sset.category_ids.append(s.category_id)
    sset.category_ids = list(dict.fromkeys(sset.category_ids))
    return sset


def create_standard_set(db: Database, body: StandardSetIn) -> StandardSet:
    with db.lock:
        _validate_set(db, body.category_ids, body.supplies)
        return db.standard_sets.save(_normalize_set(StandardSet(**body.model_dump())))


def update_standard_set(db: Database, set_id: str, patch: BaseModel) -> StandardSet:
    with db.lock:
        current = _require(db.standard_sets, set_id, "Standard set")
        changes = patch.model_dump(exclude_unset=True)
        merged = StandardSet.model_validate(current.model_dump() | changes)
        _validate_set(db, merged.category_ids, merged.supplies)
        return db.standard_sets.save(_normalize_set(merged))


def delete_standard_set(db: Database, set_id: str) -> None:
    with db.lock:
        _require(db.standard_sets, set_id, "Standard set")
        db.standard_sets.delete(set_id)


def standard_set_from_trip(db: Database, trip_id: str, display_name: str | None) -> StandardSet:
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        seen: dict[tuple[str, str], SetSupply] = {}
        for item in trip.items:
            key = (item.supply_id, item.category_id)
            if key not in seen and not item.personal_to:  # someone's own items aren't part of a set
                seen[key] = SetSupply(supply_id=item.supply_id, category_id=item.category_id, count=item.count)
        sset = StandardSet(
            display_name=display_name or f"{trip.display_name} set",
            category_ids=list(trip.category_ids),
            supplies=list(seen.values()),
        )
        return db.standard_sets.save(_normalize_set(sset))


# --- Editing a standard set in place (the set editor board) -----------------------


def _mutate_set(db: Database, set_id: str, fn: Callable[[StandardSet], Any]) -> StandardSet:
    with db.lock:
        sset = _require(db.standard_sets, set_id, "Standard set").model_copy(deep=True)
        fn(sset)
        return db.standard_sets.save(_normalize_set(sset))


def _set_entry(sset: StandardSet, ref: SetEntryRef) -> SetSupply:
    entry = next((s for s in sset.supplies if s.supply_id == ref.supply_id and s.category_id == ref.category_id), None)
    if entry is None:
        raise NotFound(f"That supply isn't on that card of {sset.display_name}")
    return entry


def _place_set_entries(sset: StandardSet, moving: list[SetSupply], category_id: str, before: SetEntryRef | None) -> None:
    """Put rows on a card, in front of `before` or at the end of the card.

    A row landing on a card that already has its supply merges into it (counts add up).
    """
    if before and before.category_id != category_id:
        raise Invalid("before must be a row on the target card")
    if before and any(m.supply_id == before.supply_id and m.category_id == before.category_id for m in moving):
        raise Invalid("A row can't be moved in front of itself")
    if before:
        _set_entry(sset, before)
    ids = {id(m) for m in moving}
    rest = [s for s in sset.supplies if id(s) not in ids]
    placed: list[SetSupply] = []
    for m in moving:
        m.category_id = category_id
        same = next((s for s in rest if s.supply_id == m.supply_id and s.category_id == category_id), None)
        if same:
            same.count += m.count
        elif not any(p.supply_id == m.supply_id for p in placed):
            placed.append(m)
        else:
            next(p for p in placed if p.supply_id == m.supply_id).count += m.count
    if before:
        index = next(n for n, s in enumerate(rest) if s.supply_id == before.supply_id and s.category_id == category_id)
    else:
        index = 1 + max((n for n, s in enumerate(rest) if s.category_id == category_id), default=len(rest) - 1)
    sset.supplies = rest[:index] + placed + rest[index:]
    if category_id not in sset.category_ids:
        sset.category_ids.append(category_id)


def add_set_supply(db: Database, set_id: str, body: SetSupplyIn) -> StandardSet:
    """Add a supply to a set's card. Adding one the card already has raises its count."""
    with db.lock:
        sset = _require(db.standard_sets, set_id, "Standard set")
        if body.category_id:
            _require(db.categories, body.category_id, "Category")
        if body.supply_id:
            supply = _require(db.supplies, body.supply_id, "Supply")
        elif body.new_name and body.new_name.strip():
            supply = find_or_create_supply(db, body.new_name, body.category_id, body.viewer_id, body.personal)
        else:
            raise Invalid("supply_id or new_name is required")
        category_id = body.category_id or (body.before and body.before.category_id) or supply.default_category_id
        if category_id not in db.categories:
            category_id = UNCATEGORIZED_ID
        count = body.count or supply.default_count
        if body.before:
            _set_entry(sset, body.before)

        def apply(s: StandardSet) -> None:
            ref = SetEntryRef(supply_id=supply.id, category_id=category_id)
            existing = next((x for x in s.supplies if x.supply_id == supply.id and x.category_id == category_id), None)
            if existing:
                existing.count += count
                return
            row = SetSupply(supply_id=supply.id, category_id=category_id, count=count)
            s.supplies.append(row)
            _place_set_entries(s, [row], category_id, body.before if body.before != ref else None)

        return _mutate_set(db, set_id, apply)


def set_set_supply_count(db: Database, set_id: str, body: SetSupplyCountIn) -> StandardSet:
    def apply(s: StandardSet) -> None:
        _set_entry(s, body).count = body.count

    return _mutate_set(db, set_id, apply)


def move_set_supplies(db: Database, set_id: str, body: SetMoveIn) -> StandardSet:
    """Reorder rows and/or move them to another card of the set."""
    with db.lock:
        _require(db.categories, body.category_id, "Category")
        return _mutate_set(
            db, set_id, lambda s: _place_set_entries(s, [_set_entry(s, r) for r in body.entries], body.category_id, body.before)
        )


def remove_set_supplies(db: Database, set_id: str, entries: list[SetEntryRef]) -> StandardSet:
    def apply(s: StandardSet) -> None:
        gone = {id(_set_entry(s, r)) for r in entries}
        s.supplies = [x for x in s.supplies if id(x) not in gone]

    return _mutate_set(db, set_id, apply)


def add_set_category(db: Database, set_id: str, category_id: str | None, new_name: str | None) -> StandardSet:
    """Add a card to a set (applied to a trip even while it's empty). New names join the library."""
    with db.lock:
        if category_id:
            cid = _require(db.categories, category_id, "Category").id
        elif new_name and new_name.strip():
            cid = find_or_create_category(db, new_name).id
        else:
            raise Invalid("category_id or new_name is required")

        def apply(s: StandardSet) -> None:
            if cid not in s.category_ids:
                s.category_ids.append(cid)

        return _mutate_set(db, set_id, apply)


def remove_set_category(db: Database, set_id: str, category_id: str) -> StandardSet:
    """Take a card and every supply on it off a set."""

    def apply(s: StandardSet) -> None:
        if category_id not in s.category_ids:
            raise NotFound(f"{s.display_name} has no such card")
        s.category_ids.remove(category_id)
        s.supplies = [x for x in s.supplies if x.category_id != category_id]

    return _mutate_set(db, set_id, apply)


def move_set_category(db: Database, set_id: str, category_id: str, before_id: str | None) -> StandardSet:
    def apply(s: StandardSet) -> None:
        if category_id not in s.category_ids:
            raise NotFound(f"{s.display_name} has no such card")
        if before_id == category_id:
            return
        if before_id and before_id not in s.category_ids:
            raise Invalid("before_id must be a card on the set")
        order = [c for c in s.category_ids if c != category_id]
        order.insert(order.index(before_id) if before_id else len(order), category_id)
        s.category_ids = order

    return _mutate_set(db, set_id, apply)


def adopt_trip_categories(db: Database, trip_id: str, category_id: str | None = None) -> dict[str, list[Supply]]:
    """Set each supply's library default category to the card it sits on in a trip.

    Limited to one card when category_id is given. A supply that sits on several
    cards (and no card was named) is ambiguous, so it is reported and left alone.
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        cards: dict[str, set[str]] = {}
        for item in trip.items:
            if category_id is None or item.category_id == category_id:
                cards.setdefault(item.supply_id, set()).add(item.category_id)
        updated, ambiguous = [], []
        for supply_id, cats in cards.items():
            supply = _require(db.supplies, supply_id, "Supply")
            if len(cats) > 1:
                ambiguous.append(supply)
            elif (cid := next(iter(cats))) != supply.default_category_id:
                updated.append(db.supplies.save(supply.model_copy(update={"default_category_id": cid})))
        return {"updated": updated, "ambiguous": ambiguous}


# --- Trips -------------------------------------------------------------------


def _mutate_trip(db: Database, trip_id: str, fn: Callable[[Trip], Any]) -> Trip:
    """Apply fn to a copy of the trip, bump its version and persist it.

    A change that leaves the trip as it was (such as dropping an item back where
    it came from) is not saved, so watching browsers don't refetch for nothing.
    """
    with db.lock:
        original = _require(db.trips, trip_id, "Trip")
        trip = original.model_copy(deep=True)
        fn(trip)
        if trip == original:
            return original
        trip.version += 1
        return db.trips.save(Trip.model_validate(trip.model_dump()))


def _ensure_category(trip: Trip, category_id: str) -> None:
    if category_id not in trip.category_ids:
        trip.category_ids.append(category_id)


def _ensure_member(trip: Trip, user_id: str) -> None:
    if user_id not in trip.member_ids:
        trip.member_ids.append(user_id)


def _find_item(trip: Trip, item_id: str) -> TripItem:
    item = next((i for i in trip.items if i.id == item_id), None)
    if item is None:
        raise NotFound(f"Item not found: {item_id}")
    return item


def _place_items(trip: Trip, item_ids: list[str], category_id: str, before_id: str | None) -> None:
    """Move items into a category, in front of `before_id` or at the end of its card.

    Moved items keep their relative order from the trip.
    """
    wanted = set(item_ids)
    for item_id in wanted:
        _find_item(trip, item_id)
    if before_id in wanted:
        raise Invalid("An item can't be moved in front of itself")
    moving = [i for i in trip.items if i.id in wanted]
    rest = [i for i in trip.items if i.id not in wanted]
    if before_id:
        before = _find_item(trip, before_id)
        if before.category_id != category_id:
            raise Invalid("before_id must be an item in the target category")
        index = rest.index(before)
    else:
        last = max((n for n, i in enumerate(rest) if i.category_id == category_id), default=len(rest) - 1)
        index = last + 1
    for item in moving:
        item.category_id = category_id
    trip.items = rest[:index] + moving + rest[index:]
    _ensure_category(trip, category_id)


def create_trip(db: Database, body: TripIn) -> Trip:
    with db.lock:
        for uid in body.member_ids:
            _require(db.users, uid, "User")
        return db.trips.save(Trip(**body.model_dump()))


def update_trip(db: Database, trip_id: str, patch: BaseModel) -> Trip:
    nullable = {"start_date", "end_date"}
    changes = {
        k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None or k in nullable
    }

    def apply(trip: Trip) -> None:
        for key, value in changes.items():
            setattr(trip, key, value)

    return _mutate_trip(db, trip_id, apply)


def delete_trip(db: Database, trip_id: str) -> None:
    with db.lock:
        _require(db.trips, trip_id, "Trip")
        db.trips.delete(trip_id)


def clone_trip(db: Database, trip_id: str, body: CloneIn) -> Trip:
    """Create a new trip using an existing one as a template."""
    with db.lock:
        source = _require(db.trips, trip_id, "Trip")
        keep_owners = body.keep_owners and body.keep_members

        def copied_claims(item: TripItem) -> list[Contribution]:
            if keep_owners:
                return [
                    c.model_copy(update={"packed": False, "status": Status.NEEDED if body.reset_status_to_needed else c.status})
                    for c in item.contributions
                ]
            # A personal item always comes with its owner's claim.
            return [Contribution(owner_id=item.personal_to, count=item.count)] if item.personal_to else []

        items = [
            TripItem(
                supply_id=i.supply_id,
                category_id=i.category_id,
                count=i.count,
                per_person=i.per_person,
                contributions=copied_claims(i),
                notes=i.notes,
                personal_to=i.personal_to,
            )
            for i in source.items
            # Personal items only make sense with their owner along.
            if body.keep_members or not i.personal_to
        ]
        # What was forgotten last time goes on the list this time.
        have = {i.supply_id for i in items}
        category_ids = list(source.category_ids)
        for f in source.forgotten:
            supply = db.supplies.get(f.supply_id)
            if supply is None or supply.id in have:
                continue
            if supply.personal_to and not (body.keep_members and supply.personal_to in source.member_ids):
                continue  # someone's own supply only comes along with them
            cid = supply.default_category_id if supply.default_category_id in db.categories else UNCATEGORIZED_ID
            items.append(_library_item(supply, cid, supply.default_count))
            have.add(supply.id)
            if cid not in category_ids:
                category_ids.append(cid)
        trip = Trip(
            display_name=body.display_name,
            description=source.description,
            member_ids=list(source.member_ids) if body.keep_members else [],
            category_ids=category_ids,
            items=items,
            meals=[
                m.model_copy(
                    update={
                        "id": new_id(),
                        "owner_id": m.owner_id if body.keep_members else None,
                        "ingredients": [TripIngredient(name=x.name, amount=x.amount) for x in m.ingredients],
                    }
                )
                for m in source.meals
            ],
            meal_days=source.meal_days,
            template_source_id=source.id,
        )
        return db.trips.save(trip)


def add_member(db: Database, trip_id: str, user_id: str) -> Trip:
    with db.lock:
        _require(db.users, user_id, "User")
        return _mutate_trip(db, trip_id, lambda t: _ensure_member(t, user_id))


def remove_member(db: Database, trip_id: str, user_id: str) -> Trip:
    return _mutate_trip(db, trip_id, lambda t: _drop_user_from_trip(t, user_id))


def add_trip_category(db: Database, trip_id: str, category_id: str | None, new_name: str | None) -> Trip:
    with db.lock:
        if category_id:
            _require(db.categories, category_id, "Category")
        elif new_name and new_name.strip():
            category_id = find_or_create_category(db, new_name).id
        else:
            raise Invalid("category_id or new_name is required")
        return _mutate_trip(db, trip_id, lambda t: _ensure_category(t, category_id))


def remove_trip_category(db: Database, trip_id: str, category_id: str) -> Trip:
    """Take a category card off the trip, along with its items (undo: restore_removal)."""
    return _mutate_trip(db, trip_id, lambda t: _take_off(t, category_ids={category_id}))


def move_trip_category(db: Database, trip_id: str, category_id: str, before_id: str | None) -> Trip:
    """Reorder a category card: in front of `before_id`, or last."""

    def apply(trip: Trip) -> None:
        if category_id not in trip.category_ids:
            raise NotFound(f"Category not on this trip: {category_id}")
        if before_id == category_id:
            return
        if before_id and before_id not in trip.category_ids:
            raise NotFound(f"Category not on this trip: {before_id}")
        ids = [c for c in trip.category_ids if c != category_id]
        ids.insert(ids.index(before_id) if before_id else len(ids), category_id)
        trip.category_ids = ids

    return _mutate_trip(db, trip_id, apply)


def set_category_packed(db: Database, trip_id: str, category_id: str, packed: bool, viewer_id: str | None = None) -> Trip:
    """Pack or unpack every contribution on a card. Unclaimed items stay as they are.

    Personal items are only touched for their owner, when `viewer_id` is them.
    """

    def apply(trip: Trip) -> None:
        for item in trip.items:
            if item.category_id == category_id and item.personal_to in (None, viewer_id):
                for c in item.contributions:
                    _set_contribution(c, packed=packed)

    return _mutate_trip(db, trip_id, apply)


def set_category_status(db: Database, trip_id: str, category_id: str, status: Status, viewer_id: str | None = None) -> Trip:
    """Mark every claim on a card as had (owned) or still to get (needed).

    Marking as had leaves packed claims packed; marking as still to get unpacks them.
    Personal items are only touched for their owner, when `viewer_id` is them.
    """

    def apply(trip: Trip) -> None:
        for item in trip.items:
            if item.category_id == category_id and item.personal_to in (None, viewer_id):
                for c in item.contributions:
                    _set_contribution(c, status=status)

    return _mutate_trip(db, trip_id, apply)


# --- Contributions -------------------------------------------------------------


def _set_contribution(c: Contribution, count: int | None = None, status: Status | None = None, packed: bool | None = None) -> None:
    """Update a contribution. Packing implies the person has it; needing it means it isn't packed."""
    if count is not None:
        c.count = count
    if status is not None:
        c.status = status
        if status == Status.NEEDED:
            c.packed = False
    if packed is not None:
        c.packed = packed
        if packed:
            c.status = Status.OWNED


def _default_share(trip: Trip, item: TripItem) -> int:
    """What a new contributor brings by default: one each, or whatever is still missing."""
    if item.per_person:
        return 1
    return max(1, item.target(len(trip.member_ids)) - item.covered())


def _check_personal(item: TripItem) -> None:
    """A personal item has exactly one claim, its owner's, and a fixed count."""
    if not item.personal_to:
        return
    if item.per_person:
        raise Invalid("A personal item can't be one per person")
    if [c.owner_id for c in item.contributions] != [item.personal_to]:
        raise Invalid("Only its owner can bring a personal item")


def _set_personal(trip: Trip, item: TripItem, owner_id: str | None) -> None:
    """Make the item someone's own (they bring all of it), or share it with the group again."""
    if owner_id is None:
        item.personal_to = None
        return
    if any(c.owner_id != owner_id for c in item.contributions):
        raise Invalid("Others are bringing this item, so it can't be made personal")
    if item.per_person:
        item.per_person = False
        item.count = 1
    item.personal_to = owner_id
    c = item.contribution(owner_id)
    if c is None:
        item.contributions.append(Contribution(owner_id=owner_id, count=item.count))
        _ensure_member(trip, owner_id)
    else:
        item.count = max(item.count, c.count)


def _upsert_contribution(trip: Trip, item: TripItem, owner_id: str, patch: ContributionPatch) -> None:
    if item.personal_to and item.personal_to != owner_id:
        raise Invalid("Only its owner can bring a personal item")
    c = item.contribution(owner_id)
    if c is None:
        c = Contribution(owner_id=owner_id, count=patch.count or _default_share(trip, item))
        item.contributions.append(c)
        _ensure_member(trip, owner_id)
    _set_contribution(c, patch.count, patch.status, patch.packed)


def _clean_contributions(db: Database, contributions: list[Contribution]) -> list[Contribution]:
    """Validate owners and merge duplicates (one contribution per person)."""
    merged: dict[str, Contribution] = {}
    for c in contributions:
        _require(db.users, c.owner_id, "User")
        if c.owner_id in merged:
            merged[c.owner_id].count += c.count
        else:
            merged[c.owner_id] = c.model_copy()
    for c in merged.values():
        _set_contribution(c, status=c.status, packed=c.packed)  # keep packed/status consistent
    return list(merged.values())


def set_contribution(db: Database, trip_id: str, item_id: str, user_id: str, patch: ContributionPatch) -> Trip:
    """Claim (part of) an item for a person, or change their claim. They join the trip."""
    with db.lock:
        _require(db.users, user_id, "User")

        def apply(trip: Trip) -> None:
            item = _find_item(trip, item_id)
            _upsert_contribution(trip, item, user_id, patch)
            if item.personal_to:
                item.count = item.contributions[0].count

        return _mutate_trip(db, trip_id, apply)


def remove_contribution(db: Database, trip_id: str, item_id: str, user_id: str) -> Trip:
    def apply(trip: Trip) -> None:
        item = _find_item(trip, item_id)
        if not item.contribution(user_id):
            raise NotFound(f"{user_id} is not bringing this item")
        if item.personal_to == user_id:
            raise Invalid("A personal item's owner always brings it; remove the item instead")
        item.contributions = [c for c in item.contributions if c.owner_id != user_id]

    return _mutate_trip(db, trip_id, apply)


def _add_more(trip: Trip, item: TripItem, added: int, owner_id: str | None, claim: ContributionPatch) -> None:
    """Adding a supply that is already on the card means "we need `added` more of it".

    The item's count goes up, and an owner's claim grows by the same amount (or starts
    at it). Per-person items need one per member whatever their count, so for those only
    the owner's claim is recorded.
    """
    if not item.per_person:
        item.count += added
    if owner_id:
        c = item.contribution(owner_id)
        more = added if not item.per_person else None
        if c is not None and more:
            more += c.count
        _upsert_contribution(trip, item, owner_id, claim.model_copy(update={"count": more}))
        item.count = max(item.count, item.covered())


def _library_item(supply: Supply, category_id: str, count: int) -> TripItem:
    """A new trip item for a library supply; someone's own supply comes with their claim."""
    if supply.personal_to:
        return TripItem(
            supply_id=supply.id,
            category_id=category_id,
            count=count,
            personal_to=supply.personal_to,
            contributions=[Contribution(owner_id=supply.personal_to, count=count)],
        )
    return TripItem(supply_id=supply.id, category_id=category_id, count=count, per_person=supply.per_person)


def add_item(db: Database, trip_id: str, body: ItemIn) -> Trip:
    """Add a supply to the trip. Unknown names become new library supplies.

    Without an explicit category the supply's default category is used (or that of
    `before_id`, the item it lands in front of), and that category is added to the
    trip if it isn't there yet. A supply appears once per card: adding it to a card
    that already has it only adds the owner's claim, if one is given.
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        if body.category_id:
            _require(db.categories, body.category_id, "Category")
        before = _find_item(trip, body.before_id) if body.before_id else None
        if before and body.category_id and before.category_id != body.category_id:
            raise Invalid("before_id must be an item in the target category")
        if body.owner_id:
            _require(db.users, body.owner_id, "User")
        if body.supply_id:
            supply = _require(db.supplies, body.supply_id, "Supply")
        elif body.new_name and body.new_name.strip():
            supply = find_or_create_supply(db, body.new_name, body.category_id, body.owner_id, body.personal)
        else:
            raise Invalid("supply_id or new_name is required")
        owner_id = body.owner_id
        if supply.personal_to:
            # Someone's own library supply always becomes their own trip item.
            if owner_id and owner_id != supply.personal_to:
                raise Invalid(f"{supply.display_name} is someone's own supply; only they can bring it")
            owner_id = supply.personal_to
        personal_to = owner_id if body.personal or supply.personal_to else None
        if body.personal and not personal_to:
            raise Invalid("A personal item needs an owner_id")

        category_id = body.category_id or (before and before.category_id) or supply.default_category_id
        if category_id not in db.categories:
            category_id = UNCATEGORIZED_ID
        claim = ContributionPatch(count=body.count, status=body.status)

        def apply(trip: Trip) -> None:
            _ensure_category(trip, category_id)
            # Someone's own item and the group's item of the same supply are separate rows.
            existing = next(
                (i for i in trip.items if i.supply_id == supply.id and i.category_id == category_id and i.personal_to == personal_to),
                None,
            )
            if existing:
                _add_more(trip, existing, body.count or supply.default_count, owner_id, claim)
                _check_personal(existing)
                return
            item = TripItem(
                supply_id=supply.id,
                category_id=category_id,
                count=body.count or supply.default_count,
                per_person=False if personal_to else supply.per_person if body.per_person is None else body.per_person,
                personal_to=personal_to,
            )
            trip.items.append(item)
            if owner_id:
                _upsert_contribution(trip, item, owner_id, claim.model_copy(update={"count": None}))
            if body.before_id:
                _place_items(trip, [item.id], category_id, body.before_id)

        return _mutate_trip(db, trip_id, apply)


def update_item(db: Database, trip_id: str, item_id: str, patch: ItemPatch) -> Trip:
    with db.lock:
        changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
        if "category_id" in changes:
            _require(db.categories, changes["category_id"], "Category")
        status, packed = changes.pop("status", None), changes.pop("packed", None)
        set_personal = "personal_to" in patch.model_fields_set  # null shares it again
        changes.pop("personal_to", None)
        if patch.personal_to:
            _require(db.users, patch.personal_to, "User")
        if patch.contributions is not None:
            changes["contributions"] = _clean_contributions(db, patch.contributions)

        def apply(trip: Trip) -> None:
            item = _find_item(trip, item_id)
            old_category = item.category_id
            for key, value in changes.items():
                setattr(item, key, value)
            if set_personal:
                _set_personal(trip, item, patch.personal_to)
            _check_personal(item)
            if item.personal_to:
                # The owner brings all of it: a new count is their claim, and vice versa.
                c = item.contributions[0]
                if "count" in changes:
                    c.count = item.count
                else:
                    item.count = c.count
            for c in item.contributions:
                _ensure_member(trip, c.owner_id)
                _set_contribution(c, status=status, packed=packed)
            if item.category_id != old_category:
                _place_items(trip, [item.id], item.category_id, None)  # lands at the end of its new card
            _ensure_category(trip, item.category_id)

        return _mutate_trip(db, trip_id, apply)


def move_items(db: Database, trip_id: str, body: ItemMoveIn) -> Trip:
    """Move items to a position in a category card (reorder and/or recategorize)."""
    with db.lock:
        _require(db.categories, body.category_id, "Category")
        return _mutate_trip(db, trip_id, lambda t: _place_items(t, body.item_ids, body.category_id, body.before_id))


def delete_item(db: Database, trip_id: str, item_id: str) -> Trip:
    return delete_items(db, trip_id, [item_id])


def delete_items(db: Database, trip_id: str, item_ids: list[str]) -> Trip:
    """Take items off the trip in one go, remembered as one removal (undo: restore_removal)."""

    def apply(trip: Trip) -> None:
        for item_id in item_ids:
            _find_item(trip, item_id)
        _take_off(trip, item_ids=set(item_ids))

    return _mutate_trip(db, trip_id, apply)


# --- Undoing removals ------------------------------------------------------------


def _take_off(
    trip: Trip,
    item_ids: set[str] = frozenset(),
    category_ids: set[str] = frozenset(),
    meal_ids: set[str] = frozenset(),
) -> Removal | None:
    """Remove items, category cards (with their items) and meals, and remember them for undo."""
    items = [i for i in trip.items if i.id in item_ids or i.category_id in category_ids]
    cards = [c for c in trip.category_ids if c in category_ids]
    meals = [m for m in trip.meals if m.id in meal_ids]
    if not (items or cards or meals):
        return None
    removal = Removal(
        items=[i.model_copy(deep=True) for i in items],
        category_ids=cards,
        meals=[m.model_copy(deep=True) for m in meals],
        category_order=list(trip.category_ids),
        item_order=[i.id for i in trip.items],
        meal_order=[m.id for m in trip.meals],
    )
    gone = {i.id for i in items}
    trip.items = [i for i in trip.items if i.id not in gone]
    trip.category_ids = [c for c in trip.category_ids if c not in category_ids]
    trip.meals = [m for m in trip.meals if m.id not in meal_ids]
    trip.removed = (trip.removed + [removal])[-REMOVALS_KEPT:]
    return removal


def _insert_in_order[T](seq: list[T], obj: T, key: Callable[[T], str], order: list[str], same: Callable[[T], bool] = lambda _: True) -> None:
    """Put obj back where `order` had it: in front of the next thing that is still there
    (among those that are `same`), else after the last of those, else at the end."""
    k = key(obj)
    following = order[order.index(k) + 1 :] if k in order else []
    kin = {key(x): n for n, x in enumerate(seq) if same(x)}
    everything = {key(x): n for n, x in enumerate(seq)}
    for positions in (kin, everything):
        for nxt in following:
            if nxt in positions:
                seq.insert(positions[nxt], obj)
                return
        if positions is kin and kin:
            seq.insert(max(kin.values()) + 1, obj)
            return
    seq.append(obj)


def restore_removal(db: Database, trip_id: str, removal_id: str | None = None) -> Trip:
    """Put back what a removal took off the trip (the latest one by default), where it was.

    Anything that has since come back, or whose supply, category or person was deleted
    from the library, is skipped (or for a category, moved to Uncategorized).
    """
    with db.lock:

        def apply(trip: Trip) -> None:
            removal = next((r for r in trip.removed if r.id == removal_id), None) if removal_id else (trip.removed or [None])[-1]
            if removal is None:
                raise NotFound("Nothing to undo" if not removal_id else f"Removal not found (or already undone): {removal_id}")
            trip.removed = [r for r in trip.removed if r.id != removal.id]
            for cid in removal.category_ids:
                if cid in db.categories and cid not in trip.category_ids:
                    _insert_in_order(trip.category_ids, cid, lambda c: c, removal.category_order)
            have = {i.id for i in trip.items}
            for old in removal.items:
                if old.id in have or old.supply_id not in db.supplies:
                    continue
                if old.personal_to and old.personal_to not in db.users:
                    continue
                item = old.model_copy(deep=True)
                if item.category_id not in db.categories:
                    item.category_id = UNCATEGORIZED_ID
                item.contributions = [c for c in item.contributions if c.owner_id in db.users]
                for c in item.contributions:
                    _ensure_member(trip, c.owner_id)
                if item.category_id not in trip.category_ids:
                    _insert_in_order(trip.category_ids, item.category_id, lambda c: c, removal.category_order)
                _insert_in_order(trip.items, item, lambda i: i.id, removal.item_order, lambda i: i.category_id == item.category_id)
            have_meals = {m.id for m in trip.meals}
            for old in removal.meals:
                if old.id in have_meals:
                    continue
                meal = old.model_copy(deep=True)
                if meal.owner_id and meal.owner_id not in db.users:
                    meal.owner_id = None
                if meal.owner_id:
                    _ensure_member(trip, meal.owner_id)
                _insert_in_order(trip.meals, meal, lambda m: m.id, removal.meal_order)

        return _mutate_trip(db, trip_id, apply)


def apply_standard_set(db: Database, trip_id: str, set_id: str) -> Trip:
    """Merge a standard set into a trip, skipping supplies already in the same category."""
    with db.lock:
        sset = _require(db.standard_sets, set_id, "Standard set")

        def apply(trip: Trip) -> None:
            for cid in sset.category_ids:
                if cid in db.categories:
                    _ensure_category(trip, cid)
            existing = {(i.supply_id, i.category_id) for i in trip.items if not i.personal_to}
            for s in sset.supplies:
                if s.supply_id not in db.supplies or (s.supply_id, s.category_id) in existing:
                    continue
                supply = db.supplies.get(s.supply_id)
                if supply.personal_to and (
                    supply.personal_to not in trip.member_ids
                    or any(i.supply_id == supply.id and i.personal_to == supply.personal_to for i in trip.items)
                ):
                    continue  # someone's own supply: only for them, and only once
                cid = s.category_id if s.category_id in db.categories else UNCATEGORIZED_ID
                _ensure_category(trip, cid)
                trip.items.append(_library_item(supply, cid, s.count))
                existing.add((s.supply_id, cid))

        return _mutate_trip(db, trip_id, apply)


# --- Meals (library) -----------------------------------------------------------


def _dedupe(ingredients: list[MealIngredient]) -> list[MealIngredient]:
    """One line per ingredient name (case-insensitive); the first one wins."""
    seen: dict[str, MealIngredient] = {}
    for x in ingredients:
        seen.setdefault(x.name.casefold(), MealIngredient(name=x.name, amount=x.amount))
    return list(seen.values())


def create_meal(db: Database, body: MealIn) -> Meal:
    with db.lock:
        return db.meals.save(
            Meal(display_name=body.display_name, description=body.description, ingredients=_dedupe(body.ingredients))
        )


def update_meal(db: Database, meal_id: str, patch: BaseModel) -> Meal:
    with db.lock:
        meal = _require(db.meals, meal_id, "Meal")
        changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
        if getattr(patch, "ingredients", None) is not None:
            changes["ingredients"] = [x.model_dump() for x in _dedupe(patch.ingredients)]
        return db.meals.save(Meal.model_validate(meal.model_dump() | changes))


def delete_meal(db: Database, meal_id: str) -> None:
    """Delete a library meal. Trips keep their copies; they just lose the link."""
    with db.lock:
        _require(db.meals, meal_id, "Meal")

        def unlink(t: Trip) -> None:
            for m in t.meals:
                if m.meal_id == meal_id:
                    m.meal_id = None

        for trip in db.trips.all():
            if any(m.meal_id == meal_id for m in trip.meals):
                _mutate_trip(db, trip.id, unlink)
        db.meals.delete(meal_id)


# --- Meals (trip) ---------------------------------------------------------------


def _find_meal(trip: Trip, trip_meal_id: str) -> TripMeal:
    meal = next((m for m in trip.meals if m.id == trip_meal_id), None)
    if meal is None:
        raise NotFound(f"Meal not found on this trip: {trip_meal_id}")
    return meal


def _find_ingredient(meal: TripMeal, ingredient_id: str) -> TripIngredient:
    found = next((x for x in meal.ingredients if x.id == ingredient_id), None)
    if found is None:
        raise NotFound(f"Ingredient not found: {ingredient_id}")
    return found


def add_trip_meal(db: Database, trip_id: str, body: TripMealIn) -> Trip:
    """Put a meal in a day slot, bringing along a library meal's ingredients.

    A new name reuses the library meal of that name, or creates one.
    """
    with db.lock:
        _require(db.trips, trip_id, "Trip")
        if body.meal_id:
            library = _require(db.meals, body.meal_id, "Meal")
        elif body.new_name and body.new_name.strip():
            library = _find_by_name(db.meals, body.new_name) or db.meals.save(Meal(display_name=body.new_name))
        else:
            raise Invalid("meal_id or new_name is required")
        if body.owner_id:
            _require(db.users, body.owner_id, "User")

        def apply(trip: Trip) -> None:
            trip.meals.append(
                TripMeal(
                    display_name=library.display_name,
                    day=body.day,
                    slot=body.slot,
                    meal_id=library.id,
                    owner_id=body.owner_id,
                    notes=body.notes,
                    ingredients=[TripIngredient(name=x.name, amount=x.amount) for x in library.ingredients],
                )
            )
            if body.owner_id:
                _ensure_member(trip, body.owner_id)

        return _mutate_trip(db, trip_id, apply)


def update_trip_meal(db: Database, trip_id: str, trip_meal_id: str, patch: TripMealPatch) -> Trip:
    """Rename, move or annotate a meal, or set its owner (who joins the trip; null clears it)."""
    with db.lock:
        changes = {
            k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None or k == "owner_id"
        }
        if changes.get("owner_id"):
            _require(db.users, changes["owner_id"], "User")

        def apply(trip: Trip) -> None:
            meal = _find_meal(trip, trip_meal_id)
            updated = TripMeal.model_validate(meal.model_dump() | changes)
            trip.meals = [updated if m.id == meal.id else m for m in trip.meals]
            if updated.owner_id:
                _ensure_member(trip, updated.owner_id)

        return _mutate_trip(db, trip_id, apply)


def remove_trip_meal(db: Database, trip_id: str, trip_meal_id: str) -> Trip:
    """Take a meal off the trip (undo: restore_removal). The library meal is unchanged."""

    def apply(trip: Trip) -> None:
        _find_meal(trip, trip_meal_id)
        _take_off(trip, meal_ids={trip_meal_id})

    return _mutate_trip(db, trip_id, apply)


def add_ingredient(db: Database, trip_id: str, trip_meal_id: str, body: IngredientIn) -> Trip:
    """Add an ingredient to a trip meal, and to the library meal it is linked to.

    A name the meal already has (case-insensitive) isn't added twice.
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        meal = _find_meal(trip, trip_meal_id)
        key = body.name.casefold()
        library = db.meals.get(meal.meal_id) if meal.meal_id else None
        if library and not any(x.name.casefold() == key for x in library.ingredients):
            entry = MealIngredient(name=body.name, amount=body.amount)
            db.meals.save(library.model_copy(update={"ingredients": [*library.ingredients, entry]}))

        def apply(trip: Trip) -> None:
            meal = _find_meal(trip, trip_meal_id)
            if not any(x.name.casefold() == key for x in meal.ingredients):
                meal.ingredients.append(TripIngredient(name=body.name, amount=body.amount))

        return _mutate_trip(db, trip_id, apply)


def update_ingredient(db: Database, trip_id: str, trip_meal_id: str, ingredient_id: str, patch: IngredientPatch) -> Trip:
    """Check or uncheck an ingredient, or change its name or amount (on this trip only)."""
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}

    def apply(trip: Trip) -> None:
        meal = _find_meal(trip, trip_meal_id)
        current = _find_ingredient(meal, ingredient_id)
        updated = TripIngredient.model_validate(current.model_dump() | changes)
        meal.ingredients = [updated if x.id == ingredient_id else x for x in meal.ingredients]

    return _mutate_trip(db, trip_id, apply)


def set_meal_checked(db: Database, trip_id: str, trip_meal_id: str, checked: bool) -> Trip:
    """Check or uncheck every ingredient of a meal."""

    def apply(trip: Trip) -> None:
        for x in _find_meal(trip, trip_meal_id).ingredients:
            x.checked = checked

    return _mutate_trip(db, trip_id, apply)


def remove_ingredient(db: Database, trip_id: str, trip_meal_id: str, ingredient_id: str) -> Trip:
    """Remove an ingredient from a trip meal. The library meal keeps it."""

    def apply(trip: Trip) -> None:
        meal = _find_meal(trip, trip_meal_id)
        _find_ingredient(meal, ingredient_id)
        meal.ingredients = [x for x in meal.ingredients if x.id != ingredient_id]

    return _mutate_trip(db, trip_id, apply)


def save_trip_meal_to_library(db: Database, trip_id: str, trip_meal_id: str) -> Meal:
    """Make the library meal match this trip meal's name and ingredients.

    Creates the library meal when the trip meal isn't linked to one (or it was deleted).
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        meal = _find_meal(trip, trip_meal_id)
        ingredients = [MealIngredient(name=x.name, amount=x.amount) for x in meal.ingredients]
        library = (db.meals.get(meal.meal_id) if meal.meal_id else None) or Meal(display_name=meal.display_name)
        library = db.meals.save(
            library.model_copy(update={"display_name": meal.display_name, "ingredients": ingredients})
        )
        if meal.meal_id != library.id:

            def link(t: Trip) -> None:
                _find_meal(t, trip_meal_id).meal_id = library.id

            _mutate_trip(db, trip_id, link)
        return library


# --- What did I forget? ----------------------------------------------------------


def log_forgotten(db: Database, trip_id: str, body: ForgottenIn) -> Trip:
    """Record a supply someone wished they had on this trip. Logging it twice is a no-op."""
    with db.lock:
        _require(db.trips, trip_id, "Trip")
        if body.by:
            _require(db.users, body.by, "User")
        if body.supply_id:
            supply = _require(db.supplies, body.supply_id, "Supply")
        elif body.new_name and body.new_name.strip():
            supply = find_or_create_supply(db, body.new_name, None, body.by)
        else:
            raise Invalid("supply_id or new_name is required")

        def apply(trip: Trip) -> None:
            if not any(f.supply_id == supply.id for f in trip.forgotten):
                trip.forgotten.append(Forgotten(supply_id=supply.id, by=body.by))

        return _mutate_trip(db, trip_id, apply)


def remove_forgotten(db: Database, trip_id: str, entry_id: str) -> Trip:
    def apply(trip: Trip) -> None:
        if not any(f.id == entry_id for f in trip.forgotten):
            raise NotFound(f"Forgotten entry not found: {entry_id}")
        trip.forgotten = [f for f in trip.forgotten if f.id != entry_id]

    return _mutate_trip(db, trip_id, apply)


def forgotten_elsewhere(db: Database, trip_id: str) -> dict[str, list[Trip]]:
    """Supplies forgotten on other trips -> those trips, most recent trip first."""
    with db.lock:
        out: dict[str, list[Trip]] = {}
        for t in db.trips.all():
            if t.id == trip_id:
                continue
            for f in t.forgotten:
                out.setdefault(f.supply_id, []).append(t)
        for trips in out.values():
            trips.sort(key=lambda t: t.start_date or t.end_date or date.min, reverse=True)
        return out


def reminders(db: Database, trip_id: str, viewer_id: str | None = None) -> list[Supply]:
    """Supplies forgotten on other trips that aren't on this one (and weren't skipped).

    With a viewer, other people's own supplies are left out.
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        on_trip = {i.supply_id for i in trip.items}
        out = []
        for supply_id in forgotten_elsewhere(db, trip_id):
            supply = db.supplies.get(supply_id)
            if (
                supply
                and not supply.archived
                and supply_id not in on_trip
                and supply_id not in trip.skipped_reminders
                and (viewer_id is None or visible_to(supply, viewer_id))
            ):
                out.append(supply)
        return sorted(out, key=lambda s: s.display_name.casefold())


def skip_reminder(db: Database, trip_id: str, supply_id: str, skipped: bool = True) -> Trip:
    """Stop (or resume) reminding this trip about a supply forgotten elsewhere."""
    with db.lock:
        _require(db.supplies, supply_id, "Supply")

        def apply(trip: Trip) -> None:
            rest = [s for s in trip.skipped_reminders if s != supply_id]
            trip.skipped_reminders = [*rest, supply_id] if skipped else rest

        return _mutate_trip(db, trip_id, apply)


# --- Trip notes ----------------------------------------------------------------


def _find_note(trip: Trip, note_id: str) -> TripNote:
    note = next((n for n in trip.notes if n.id == note_id), None)
    if note is None:
        raise NotFound(f"Note not found: {note_id}")
    return note


def add_note(db: Database, trip_id: str, body: NoteIn) -> Trip:
    """Add a note to the top of the trip's notes."""
    with db.lock:
        if body.by:
            _require(db.users, body.by, "User")

        def apply(trip: Trip) -> None:
            trip.notes.insert(0, TripNote(text=body.text, pinned=body.pinned, by=body.by))

        return _mutate_trip(db, trip_id, apply)


def update_note(db: Database, trip_id: str, note_id: str, patch: NotePatch) -> Trip:
    """Edit a note's text and/or pin it. Saving the same text again changes nothing."""
    with db.lock:
        if patch.by:
            _require(db.users, patch.by, "User")

        def apply(trip: Trip) -> None:
            note = _find_note(trip, note_id)
            if patch.pinned is not None:
                note.pinned = patch.pinned
            if patch.text is not None and patch.text != note.text:
                note.text = patch.text
                note.updated_at = utc_now()
                note.updated_by = patch.by if patch.by != note.by else None

        return _mutate_trip(db, trip_id, apply)


def remove_note(db: Database, trip_id: str, note_id: str) -> Trip:
    def apply(trip: Trip) -> None:
        _find_note(trip, note_id)
        trip.notes = [n for n in trip.notes if n.id != note_id]

    return _mutate_trip(db, trip_id, apply)


def sorted_notes(trip: Trip) -> list[TripNote]:
    """Pinned notes first, then the rest; newest first within each group (as the app shows them)."""
    return sorted(trip.notes, key=lambda n: not n.pinned)  # stable: notes are stored newest first
