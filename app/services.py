"""Business rules: validation, cascades and trip composition.

Every public function takes the Database lock, so each call is atomic with
respect to other requests. Objects are deep-copied before mutation so a failed
write never leaves the in-memory cache half-updated.
"""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from .models import (
    UNCATEGORIZED_ID,
    new_id,
    Category,
    CloneIn,
    Contribution,
    ContributionPatch,
    ItemIn,
    ItemMoveIn,
    IngredientIn,
    ItemPatch,
    Meal,
    MealIn,
    MealIngredient,
    SetSupply,
    StandardSet,
    StandardSetIn,
    Status,
    Supply,
    SupplyIn,
    Trip,
    TripIn,
    TripItem,
    TripMeal,
    TripMealIn,
    TripMealPatch,
    User,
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
                or any(i.contribution(user_id) for i in trip.items)
                or any(m.owner_id == user_id for m in trip.meals)
            ):
                _mutate_trip(db, trip.id, lambda t: _drop_user_from_trip(t, user_id))
        db.users.delete(user_id)


def _drop_user_from_trip(trip: Trip, user_id: str) -> None:
    trip.member_ids = [m for m in trip.member_ids if m != user_id]
    for item in trip.items:
        item.contributions = [c for c in item.contributions if c.owner_id != user_id]
    for meal in trip.meals:
        if meal.owner_id == user_id:
            meal.owner_id = None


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
                    had_items = had_items or item.meal_id is None
            trip.category_ids = _replace_category(trip.category_ids, category_id, UNCATEGORIZED_ID)
            if had_items and UNCATEGORIZED_ID not in trip.category_ids:
                trip.category_ids.append(UNCATEGORIZED_ID)

        for trip in db.trips.all():
            if category_id in trip.category_ids or any(i.category_id == category_id for i in trip.items):
                _mutate_trip(db, trip.id, move_to_uncategorized)

        db.categories.delete(category_id)


# --- Supplies ----------------------------------------------------------------


def create_supply(db: Database, body: SupplyIn) -> Supply:
    with db.lock:
        _require(db.categories, body.default_category_id, "Category")
        return db.supplies.save(Supply(**body.model_dump()))


def find_or_create_supply(db: Database, name: str, category_id: str | None) -> Supply:
    """Reuse a library supply by (case-insensitive) name, un-archiving it if needed."""
    with db.lock:
        existing = _find_by_name(db.supplies, name)
        if existing:
            if existing.archived:
                existing = db.supplies.save(existing.model_copy(update={"archived": False}))
            return existing
        return create_supply(
            db, SupplyIn(display_name=name, default_category_id=category_id or UNCATEGORIZED_ID)
        )


def update_supply(db: Database, supply_id: str, patch: BaseModel) -> Supply:
    with db.lock:
        if getattr(patch, "default_category_id", None):
            _require(db.categories, patch.default_category_id, "Category")
        return _patch(db.supplies, supply_id, "Supply", patch)


def supply_in_use(db: Database, supply_id: str) -> bool:
    return (
        any(i.supply_id == supply_id for t in db.trips.all() for i in t.items)
        or any(s.supply_id == supply_id for ss in db.standard_sets.all() for s in ss.supplies)
        or any(x.supply_id == supply_id for m in db.meals.all() for x in m.ingredients)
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
        for item in _card_items(trip):
            key = (item.supply_id, item.category_id)
            if key not in seen:
                seen[key] = SetSupply(supply_id=item.supply_id, category_id=item.category_id, count=item.count)
        sset = StandardSet(
            display_name=display_name or f"{trip.display_name} set",
            category_ids=list(trip.category_ids),
            supplies=list(seen.values()),
        )
        return db.standard_sets.save(_normalize_set(sset))


def adopt_trip_categories(db: Database, trip_id: str, category_id: str | None = None) -> dict[str, list[Supply]]:
    """Set each supply's library default category to the card it sits on in a trip.

    Limited to one card when category_id is given. A supply that sits on several
    cards (and no card was named) is ambiguous, so it is reported and left alone.
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        cards: dict[str, set[str]] = {}
        for item in _card_items(trip):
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


def _card_items(trip: Trip) -> list[TripItem]:
    """Items on category cards, i.e. everything but meal ingredients."""
    return [i for i in trip.items if i.meal_id is None]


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
    if any(i.meal_id for i in moving):
        raise Invalid("Meal ingredients can't be moved onto a category card")
    rest = [i for i in trip.items if i.id not in wanted]
    if before_id:
        before = _find_item(trip, before_id)
        if before.category_id != category_id or before.meal_id:
            raise Invalid("before_id must be an item in the target category")
        index = rest.index(before)
    else:
        last = max(
            (n for n, i in enumerate(rest) if i.category_id == category_id and i.meal_id is None),
            default=len(rest) - 1,
        )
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
        meals = [
            m.model_copy(update={"id": new_id(), "owner_id": m.owner_id if body.keep_members else None})
            for m in source.meals
        ]
        meal_ids = {old.id: new.id for old, new in zip(source.meals, meals, strict=True)}
        items = [
            TripItem(
                supply_id=i.supply_id,
                category_id=i.category_id,
                count=i.count,
                per_person=i.per_person,
                contributions=[
                    c.model_copy(update={"packed": False, "status": Status.NEEDED if body.reset_status_to_needed else c.status})
                    for c in i.contributions
                ]
                if keep_owners
                else [],
                notes=i.notes,
                meal_id=meal_ids.get(i.meal_id) if i.meal_id else None,
            )
            for i in source.items
            if i.meal_id is None or i.meal_id in meal_ids
        ]
        trip = Trip(
            display_name=body.display_name,
            description=source.description,
            member_ids=list(source.member_ids) if body.keep_members else [],
            category_ids=list(source.category_ids),
            items=items,
            meals=meals,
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
    """Take a category card off the trip, along with its items."""

    def apply(trip: Trip) -> None:
        trip.category_ids = [c for c in trip.category_ids if c != category_id]
        trip.items = [i for i in trip.items if i.category_id != category_id or i.meal_id]

    return _mutate_trip(db, trip_id, apply)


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


def set_category_packed(db: Database, trip_id: str, category_id: str, packed: bool) -> Trip:
    """Pack or unpack every contribution on a card. Unclaimed items stay as they are."""

    def apply(trip: Trip) -> None:
        for item in _card_items(trip):
            if item.category_id == category_id:
                for c in item.contributions:
                    _set_contribution(c, packed=packed)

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


def _upsert_contribution(trip: Trip, item: TripItem, owner_id: str, patch: ContributionPatch) -> None:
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
            _upsert_contribution(trip, _find_item(trip, item_id), user_id, patch)

        return _mutate_trip(db, trip_id, apply)


def remove_contribution(db: Database, trip_id: str, item_id: str, user_id: str) -> Trip:
    def apply(trip: Trip) -> None:
        item = _find_item(trip, item_id)
        if not item.contribution(user_id):
            raise NotFound(f"{user_id} is not bringing this item")
        item.contributions = [c for c in item.contributions if c.owner_id != user_id]

    return _mutate_trip(db, trip_id, apply)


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
        if before and before.meal_id:
            raise Invalid("before_id must be an item on a category card")
        if before and body.category_id and before.category_id != body.category_id:
            raise Invalid("before_id must be an item in the target category")
        if body.supply_id:
            supply = _require(db.supplies, body.supply_id, "Supply")
        elif body.new_name and body.new_name.strip():
            supply = find_or_create_supply(db, body.new_name, body.category_id)
        else:
            raise Invalid("supply_id or new_name is required")
        if body.owner_id:
            _require(db.users, body.owner_id, "User")

        category_id = body.category_id or (before and before.category_id) or supply.default_category_id
        if category_id not in db.categories:
            category_id = UNCATEGORIZED_ID
        claim = ContributionPatch(count=body.count, status=body.status)

        def apply(trip: Trip) -> None:
            _ensure_category(trip, category_id)
            existing = next(
                (i for i in _card_items(trip) if i.supply_id == supply.id and i.category_id == category_id), None
            )
            if existing:
                if body.owner_id:
                    _upsert_contribution(trip, existing, body.owner_id, claim)
                    existing.count = max(existing.count, existing.covered())  # "another one", not a duplicate row
                return
            item = TripItem(
                supply_id=supply.id,
                category_id=category_id,
                count=body.count or supply.default_count,
                per_person=supply.per_person if body.per_person is None else body.per_person,
            )
            trip.items.append(item)
            if body.owner_id:
                _upsert_contribution(trip, item, body.owner_id, claim.model_copy(update={"count": None}))
            if body.before_id:
                _place_items(trip, [item.id], category_id, body.before_id)

        return _mutate_trip(db, trip_id, apply)


def update_item(db: Database, trip_id: str, item_id: str, patch: ItemPatch) -> Trip:
    with db.lock:
        changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
        if "category_id" in changes:
            _require(db.categories, changes["category_id"], "Category")
        status, packed = changes.pop("status", None), changes.pop("packed", None)
        if patch.contributions is not None:
            changes["contributions"] = _clean_contributions(db, patch.contributions)

        def apply(trip: Trip) -> None:
            item = _find_item(trip, item_id)
            old_category = item.category_id
            for key, value in changes.items():
                setattr(item, key, value)
            for c in item.contributions:
                _ensure_member(trip, c.owner_id)
                _set_contribution(c, status=status, packed=packed)
            if item.meal_id:
                return  # an ingredient stays with its meal; no card to move to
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
    def apply(trip: Trip) -> None:
        _find_item(trip, item_id)
        trip.items = [i for i in trip.items if i.id != item_id]

    return _mutate_trip(db, trip_id, apply)


def apply_standard_set(db: Database, trip_id: str, set_id: str) -> Trip:
    """Merge a standard set into a trip, skipping supplies already in the same category."""
    with db.lock:
        sset = _require(db.standard_sets, set_id, "Standard set")

        def apply(trip: Trip) -> None:
            for cid in sset.category_ids:
                if cid in db.categories:
                    _ensure_category(trip, cid)
            existing = {(i.supply_id, i.category_id) for i in _card_items(trip)}
            for s in sset.supplies:
                if s.supply_id not in db.supplies or (s.supply_id, s.category_id) in existing:
                    continue
                cid = s.category_id if s.category_id in db.categories else UNCATEGORIZED_ID
                _ensure_category(trip, cid)
                per_person = db.supplies.get(s.supply_id).per_person
                trip.items.append(TripItem(supply_id=s.supply_id, category_id=cid, count=s.count, per_person=per_person))
                existing.add((s.supply_id, cid))

        return _mutate_trip(db, trip_id, apply)


# --- Meals (library) -----------------------------------------------------------

INGREDIENTS_CATEGORY = "Ingredients"  # default category for supplies first named as ingredients


def _ingredient_supply(db: Database, supply_id: str | None, new_name: str | None) -> Supply:
    if supply_id:
        return _require(db.supplies, supply_id, "Supply")
    if new_name and new_name.strip():
        if existing := _find_by_name(db.supplies, new_name):
            return find_or_create_supply(db, existing.display_name, None)  # un-archives it
        return find_or_create_supply(db, new_name, find_or_create_category(db, INGREDIENTS_CATEGORY).id)
    raise Invalid("supply_id or new_name is required")


def _resolve_ingredients(db: Database, specs: list) -> list[MealIngredient]:
    """Turn ingredient specs into library supplies, merging repeats of the same supply."""
    merged: dict[str, MealIngredient] = {}
    for spec in specs:
        supply = _ingredient_supply(db, spec.supply_id, spec.new_name)
        if supply.id in merged:
            merged[supply.id].count += spec.count
        else:
            merged[supply.id] = MealIngredient(supply_id=supply.id, count=spec.count)
    return list(merged.values())


def create_meal(db: Database, body: MealIn) -> Meal:
    with db.lock:
        ingredients = _resolve_ingredients(db, body.ingredients)
        return db.meals.save(Meal(display_name=body.display_name, description=body.description, ingredients=ingredients))


def update_meal(db: Database, meal_id: str, patch: BaseModel) -> Meal:
    with db.lock:
        meal = _require(db.meals, meal_id, "Meal")
        changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
        if getattr(patch, "ingredients", None) is not None:
            changes["ingredients"] = [i.model_dump() for i in _resolve_ingredients(db, patch.ingredients)]
        return db.meals.save(Meal.model_validate(meal.model_dump() | changes))


def delete_meal(db: Database, meal_id: str) -> None:
    """Delete a library meal. Trips keep their copies; they just lose the link."""
    with db.lock:
        _require(db.meals, meal_id, "Meal")
        for trip in db.trips.all():
            if any(m.meal_id == meal_id for m in trip.meals):

                def unlink(t: Trip) -> None:
                    for m in t.meals:
                        if m.meal_id == meal_id:
                            m.meal_id = None

                _mutate_trip(db, trip.id, unlink)
        db.meals.delete(meal_id)


# --- Meals (trip) ---------------------------------------------------------------


def _find_meal(trip: Trip, trip_meal_id: str) -> TripMeal:
    meal = next((m for m in trip.meals if m.id == trip_meal_id), None)
    if meal is None:
        raise NotFound(f"Meal not found on this trip: {trip_meal_id}")
    return meal


def _ingredient_item(trip: Trip, meal: TripMeal, supply: Supply, count: int | None, per_person: bool | None) -> TripItem:
    """The meal's item for a supply, created if the meal doesn't have it yet."""
    existing = next((i for i in trip.items if i.meal_id == meal.id and i.supply_id == supply.id), None)
    if existing:
        return existing
    item = TripItem(
        supply_id=supply.id,
        category_id=supply.default_category_id,
        count=count or 1,
        per_person=supply.per_person if per_person is None else per_person,
        meal_id=meal.id,
    )
    trip.items.append(item)
    return item


def add_trip_meal(db: Database, trip_id: str, body: TripMealIn) -> Trip:
    """Put a meal in a day slot, bringing along a library meal's ingredients."""
    with db.lock:
        _require(db.trips, trip_id, "Trip")
        if body.meal_id:
            library = _require(db.meals, body.meal_id, "Meal")
        elif body.new_name and body.new_name.strip():
            library = _find_by_name(db.meals, body.new_name) or db.meals.save(Meal(display_name=body.new_name))
        else:
            raise Invalid("meal_id or new_name is required")
        ingredients = [(db.supplies.get(x.supply_id), x.count) for x in library.ingredients]
        if body.owner_id:
            _require(db.users, body.owner_id, "User")

        def apply(trip: Trip) -> None:
            meal = TripMeal(
                display_name=library.display_name,
                day=body.day,
                slot=body.slot,
                meal_id=library.id,
                owner_id=body.owner_id,
                notes=body.notes,
            )
            trip.meals.append(meal)
            if meal.owner_id:
                _ensure_member(trip, meal.owner_id)
            for supply, count in ingredients:
                if supply is not None:
                    _ingredient_item(trip, meal, supply, count, None)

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


def claim_meal_ingredients(db: Database, trip_id: str, trip_meal_id: str) -> Trip:
    """Give the meal's owner every ingredient nobody (or not enough people) has claimed yet."""

    def apply(trip: Trip) -> None:
        meal = _find_meal(trip, trip_meal_id)
        if not meal.owner_id:
            raise Invalid("This meal has no owner")
        for item in trip.items:
            if item.meal_id != meal.id:
                continue
            mine = item.contribution(meal.owner_id)
            short = item.target(len(trip.member_ids)) - item.covered()
            if item.per_person:
                if not mine:
                    _upsert_contribution(trip, item, meal.owner_id, ContributionPatch())
            elif short > 0:
                if mine:
                    mine.count += short
                else:
                    _upsert_contribution(trip, item, meal.owner_id, ContributionPatch())

    return _mutate_trip(db, trip_id, apply)


def remove_trip_meal(db: Database, trip_id: str, trip_meal_id: str) -> Trip:
    """Take a meal and its ingredients off the trip. The library meal is unchanged."""

    def apply(trip: Trip) -> None:
        _find_meal(trip, trip_meal_id)
        trip.meals = [m for m in trip.meals if m.id != trip_meal_id]
        trip.items = [i for i in trip.items if i.meal_id != trip_meal_id]

    return _mutate_trip(db, trip_id, apply)


def add_ingredient(db: Database, trip_id: str, trip_meal_id: str, body: IngredientIn) -> Trip:
    """Add an ingredient to a trip meal, and to the library meal it is linked to.

    Unknown names become library supplies in the Ingredients category. Adding one the
    meal already has only adds the owner's claim, if one is given.
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        meal = _find_meal(trip, trip_meal_id)
        supply = _ingredient_supply(db, body.supply_id, body.new_name)
        if body.owner_id:
            _require(db.users, body.owner_id, "User")
        library = db.meals.get(meal.meal_id) if meal.meal_id else None
        if library and not any(x.supply_id == supply.id for x in library.ingredients):
            entry = MealIngredient(supply_id=supply.id, count=body.count or 1)
            db.meals.save(library.model_copy(update={"ingredients": [*library.ingredients, entry]}))
        claim = ContributionPatch(status=body.status)

        def apply(trip: Trip) -> None:
            item = _ingredient_item(trip, _find_meal(trip, trip_meal_id), supply, body.count, body.per_person)
            if body.owner_id:
                _upsert_contribution(trip, item, body.owner_id, claim)

        return _mutate_trip(db, trip_id, apply)


def save_trip_meal_to_library(db: Database, trip_id: str, trip_meal_id: str) -> Meal:
    """Make the library meal match this trip meal's name and ingredients.

    Creates the library meal when the trip meal isn't linked to one (or it was deleted).
    """
    with db.lock:
        trip = _require(db.trips, trip_id, "Trip")
        meal = _find_meal(trip, trip_meal_id)
        ingredients = [
            MealIngredient(supply_id=i.supply_id, count=i.count) for i in trip.items if i.meal_id == meal.id
        ]
        library = db.meals.get(meal.meal_id) if meal.meal_id else None
        if library is None:
            library = Meal(display_name=meal.display_name)
        library = db.meals.save(
            library.model_copy(update={"display_name": meal.display_name, "ingredients": ingredients})
        )
        if meal.meal_id != library.id:

            def link(t: Trip) -> None:
                _find_meal(t, trip_meal_id).meal_id = library.id

            _mutate_trip(db, trip_id, link)
        return library
