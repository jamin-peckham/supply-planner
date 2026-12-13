"""Domain models.

Two layers:
- Library objects (User, Category, Supply, StandardSet, Meal) are reusable definitions.
- A Trip composes library objects by GUID and only stores trip-specific state
  (member/category id lists, TripItems and TripMeals).
"""

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

UNCATEGORIZED_ID = "00000000-0000-0000-0000-000000000001"


def new_id() -> str:
    return str(uuid4())


def _clean_name(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("display_name must not be empty")
    return value


class Status(StrEnum):
    OWNED = "owned"
    NEEDED = "needed"


class Entity(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=new_id)
    display_name: str

    _clean = field_validator("display_name")(_clean_name)


# --- Library -----------------------------------------------------------------


class User(Entity):
    email: str = ""


class Category(Entity):
    description: str = ""
    builtin: bool = False


class Restock(BaseModel):
    """A supply flagged as used up or running low, so it gets restocked before the next trip."""

    note: str = ""
    by: str | None = None  # who flagged it
    at: date = Field(default_factory=date.today)


class Supply(Entity):
    default_category_id: str = UNCATEGORIZED_ID
    default_count: int = Field(default=1, ge=1)
    per_person: bool = False  # trips need one per member instead of default_count
    notes: str = ""
    archived: bool = False
    personal_to: str | None = None  # user whose own supply this is; hidden from everyone else
    # Replenishment: flagged as running low, and/or the date the current stock goes bad.
    restock: Restock | None = None
    expires_on: date | None = None

    @model_validator(mode="after")
    def _personal_not_per_person(self) -> "Supply":
        if self.personal_to:
            self.per_person = False  # someone's own supply is never one per member
        return self


class SetSupply(BaseModel):
    supply_id: str
    category_id: str
    count: int = Field(default=1, ge=1)


class StandardSet(Entity):
    description: str = ""
    category_ids: list[str] = Field(default_factory=list)
    supplies: list[SetSupply] = Field(default_factory=list)


class MealIngredient(BaseModel):
    """One line of a meal's shopping checklist, e.g. "Eggs" / "6"."""

    model_config = ConfigDict(extra="ignore")

    name: str
    amount: str = ""

    _clean = field_validator("name")(_clean_name)


class Meal(Entity):
    """A reusable meal: a name and its ingredient checklist."""

    description: str = ""
    ingredients: list[MealIngredient] = Field(default_factory=list)


class MealSlot(StrEnum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"


# --- Trip --------------------------------------------------------------------


class Contribution(BaseModel):
    """One person's share of a trip item. An item has at most one per owner."""

    owner_id: str
    count: int = Field(default=1, ge=1)
    status: Status = Status.NEEDED
    packed: bool = False


class TripItem(BaseModel):
    """A supply on a trip: how many are needed, and who brings how many.

    The target is `count`, or one per trip member when `per_person` is set.
    A personal item (`personal_to`) is only shown to that person: they are its one
    contributor, and it never counts per person.
    """

    id: str = Field(default_factory=new_id)
    supply_id: str
    category_id: str
    count: int = Field(default=1, ge=1)
    per_person: bool = False
    contributions: list[Contribution] = Field(default_factory=list)
    notes: str = ""
    personal_to: str | None = None  # user who keeps this item to themselves

    def contribution(self, owner_id: str) -> Contribution | None:
        return next((c for c in self.contributions if c.owner_id == owner_id), None)

    def target(self, member_count: int) -> int:
        return member_count if self.per_person else self.count

    def covered(self) -> int:
        return sum(c.count for c in self.contributions)

    def fully_packed(self, member_count: int) -> bool:
        return (
            bool(self.contributions)
            and self.covered() >= self.target(member_count)
            and all(c.packed for c in self.contributions)
        )


class Forgotten(BaseModel):
    """A supply someone wished they had brought on this trip ("What did I forget?")."""

    id: str = Field(default_factory=new_id)
    supply_id: str
    by: str | None = None  # user who logged it
    at: date = Field(default_factory=date.today)


NOTE_MAX = 10_000


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


class TripNote(BaseModel):
    """A free-form note on a trip (gate codes, directions, reminders). Pinned notes show first."""

    id: str = Field(default_factory=new_id)
    text: str = Field(max_length=NOTE_MAX)
    pinned: bool = False
    by: str | None = None  # who wrote it
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime | None = None  # last text edit; None = never edited
    updated_by: str | None = None  # who last edited it, when not the author


class TripIngredient(MealIngredient):
    """An ingredient on a trip meal: a plain checklist entry, checked once it's taken care of."""

    id: str = Field(default_factory=new_id)
    checked: bool = False


class TripMeal(Entity):
    """A meal in one of a trip's day slots, with its own ingredient checklist.
    meal_id links the library meal it came from (or was saved as)."""

    day: int = Field(default=0, ge=0)  # 0 = the first day of the trip
    slot: MealSlot = MealSlot.DINNER
    meal_id: str | None = None
    owner_id: str | None = None  # who is in charge of (cooking) this meal
    notes: str = ""
    ingredients: list[TripIngredient] = Field(default_factory=list)


class Removal(BaseModel):
    """Items, category cards or meals taken off a trip in one go, kept so it can be undone.

    `category_order` / `item_order` are the trip's order just before the removal, used to
    put things back where they were.
    """

    id: str = Field(default_factory=new_id)
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    items: list[TripItem] = Field(default_factory=list)
    category_ids: list[str] = Field(default_factory=list)
    meals: list[TripMeal] = Field(default_factory=list)
    category_order: list[str] = Field(default_factory=list)
    item_order: list[str] = Field(default_factory=list)
    meal_order: list[str] = Field(default_factory=list)


REMOVALS_KEPT = 10  # recent removals a trip remembers for undo


class Trip(Entity):
    description: str = ""
    start_date: date | None = None
    end_date: date | None = None
    member_ids: list[str] = Field(default_factory=list)
    category_ids: list[str] = Field(default_factory=list)
    items: list[TripItem] = Field(default_factory=list)
    meals: list[TripMeal] = Field(default_factory=list)
    # Days shown in the meal planner when the trip has no dates (or more days than its dates).
    meal_days: int = Field(default=0, ge=0)
    version: int = 0
    template_source_id: str | None = None
    forgotten: list[Forgotten] = Field(default_factory=list)
    # Supplies forgotten on other trips that this trip chose not to be reminded about.
    skipped_reminders: list[str] = Field(default_factory=list)
    # Recent removals, newest last, so they can be undone (see services.restore_removal).
    removed: list[Removal] = Field(default_factory=list)
    notes: list[TripNote] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_items(cls, data: Any) -> Any:
        """Convert trips saved before v0.7, whose items had one owner_id/status/packed each.

        An owned item becomes that owner's contribution. An unowned item that was marked
        owned or packed goes to the trip's first member, so nothing is lost. Rows for the
        same supply on the same card (the old way to split an item) merge into one item.
        The converted trip is written back on its next save.
        """
        if not isinstance(data, dict):
            return data
        items = data.get("items") or []
        if not any(isinstance(i, dict) and "contributions" not in i for i in items):
            return data
        members = data.get("member_ids") or []
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for raw in items:
            item = dict(raw)
            if "contributions" not in item:
                owner = item.pop("owner_id", None)
                status = item.pop("status", Status.NEEDED)
                packed = item.pop("packed", False)
                if owner is None and (packed or status == Status.OWNED) and members:
                    owner = members[0]
                item["contributions"] = (
                    [{"owner_id": owner, "count": item.get("count", 1), "status": Status.OWNED if packed else status, "packed": packed}]
                    if owner
                    else []
                )
            key = (item.get("supply_id"), item.get("category_id"))
            if key not in merged:
                merged[key] = item
                continue
            first = merged[key]
            first["count"] = first.get("count", 1) + item.get("count", 1)
            for c in item["contributions"]:
                same = next((x for x in first["contributions"] if x["owner_id"] == c["owner_id"]), None)
                if same is None:
                    first["contributions"].append(c)
                else:
                    same["count"] += c["count"]
                    same["packed"] = same["packed"] and c["packed"]
                    if c["status"] == Status.NEEDED:
                        same["status"] = Status.NEEDED
        return {**data, "items": list(merged.values())}


# --- Request bodies ----------------------------------------------------------


class UserIn(BaseModel):
    display_name: str
    email: str = ""


class UserPatch(BaseModel):
    display_name: str | None = None
    email: str | None = None


class CategoryIn(BaseModel):
    display_name: str
    description: str = ""


class CategoryPatch(BaseModel):
    display_name: str | None = None
    description: str | None = None


class SupplyIn(BaseModel):
    display_name: str
    default_category_id: str = UNCATEGORIZED_ID
    default_count: int = Field(default=1, ge=1)
    per_person: bool = False
    notes: str = ""
    personal_to: str | None = None  # only this user sees it in the library
    expires_on: date | None = None  # when the current stock expires


class SupplyPatch(BaseModel):
    display_name: str | None = None
    default_category_id: str | None = None
    default_count: int | None = Field(default=None, ge=1)
    per_person: bool | None = None
    notes: str | None = None
    archived: bool | None = None
    personal_to: str | None = None  # make it this user's own supply; null shares it again
    expires_on: date | None = None  # null clears the expiry date


class RestockIn(BaseModel):
    note: str = ""
    by: str | None = None


class RestockedIn(BaseModel):
    # The new stock's expiry date. Left out: an expiry date that has passed is cleared and a
    # future one kept. null: clear it.
    expires_on: date | None = None


class StandardSetIn(BaseModel):
    display_name: str
    description: str = ""
    category_ids: list[str] = Field(default_factory=list)
    supplies: list[SetSupply] = Field(default_factory=list)


class StandardSetPatch(BaseModel):
    display_name: str | None = None
    description: str | None = None
    category_ids: list[str] | None = None
    supplies: list[SetSupply] | None = None


class SetEntryRef(BaseModel):
    """One row of a standard set: a supply on a category card (a supply appears once per card)."""

    supply_id: str
    category_id: str


class SetSupplyIn(BaseModel):
    """Add a supply to a standard set. Unknown names become new library supplies."""

    supply_id: str | None = None
    new_name: str | None = None
    category_id: str | None = None  # default: the supply's default category
    count: int | None = Field(default=None, ge=1)  # default: the supply's default count
    before: SetEntryRef | None = None  # row to land in front of; None = end of the card
    viewer_id: str | None = None  # who is adding: name lookups only match supplies they can see
    personal: bool = False  # a new supply is the viewer's own


class SetSupplyCountIn(SetEntryRef):
    count: int = Field(ge=1)


class SetEntriesIn(BaseModel):
    entries: list[SetEntryRef]


class SetMoveIn(BaseModel):
    entries: list[SetEntryRef]
    category_id: str
    before: SetEntryRef | None = None  # row to land in front of; None = end of the card


class MealIn(BaseModel):
    display_name: str
    description: str = ""
    ingredients: list[MealIngredient] = Field(default_factory=list)


class MealPatch(BaseModel):
    display_name: str | None = None
    description: str | None = None
    ingredients: list[MealIngredient] | None = None


class TripIn(BaseModel):
    display_name: str
    description: str = ""
    start_date: date | None = None
    end_date: date | None = None
    member_ids: list[str] = Field(default_factory=list)


class TripPatch(BaseModel):
    display_name: str | None = None
    description: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    meal_days: int | None = Field(default=None, ge=0)


class CloneIn(BaseModel):
    display_name: str
    keep_members: bool = True
    keep_owners: bool = False  # keep who brings what (requires keep_members)
    reset_status_to_needed: bool = False  # for kept contributions


class TripCategoryIn(BaseModel):
    category_id: str | None = None
    new_name: str | None = None


class PackedIn(BaseModel):
    packed: bool
    viewer_id: str | None = None  # who is packing: other people's personal items are left alone


class CategoryStatusIn(BaseModel):
    status: Status
    viewer_id: str | None = None  # other people's personal items are left alone


class ItemIn(BaseModel):
    supply_id: str | None = None
    new_name: str | None = None
    category_id: str | None = None
    count: int | None = Field(default=None, ge=1)
    per_person: bool | None = None  # None = the supply's default
    owner_id: str | None = None  # claims the whole item for this person
    status: Status = Status.NEEDED  # of the owner's contribution
    before_id: str | None = None  # item to land in front of; None = end of the card
    personal: bool = False  # only the owner sees it (needs owner_id)


class ForgottenIn(BaseModel):
    supply_id: str | None = None
    new_name: str | None = None  # unknown names become library supplies
    by: str | None = None


def _clean_note(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("A note can't be empty")
    return value


class NoteIn(BaseModel):
    text: str = Field(max_length=NOTE_MAX)
    pinned: bool = False
    by: str | None = None

    _clean = field_validator("text")(_clean_note)


class NotePatch(BaseModel):
    text: str | None = Field(default=None, max_length=NOTE_MAX)
    pinned: bool | None = None
    by: str | None = None  # who is editing

    _clean = field_validator("text")(_clean_note)


class ReminderIn(BaseModel):
    supply_id: str
    skipped: bool = True


class ItemRemoveIn(BaseModel):
    item_ids: list[str] = Field(min_length=1)


class ItemMoveIn(BaseModel):
    item_ids: list[str] = Field(min_length=1)
    category_id: str
    before_id: str | None = None  # item to land in front of; None = end of the card


class CategoryMoveIn(BaseModel):
    category_id: str
    before_id: str | None = None  # card to land in front of; None = last


class ItemPatch(BaseModel):
    count: int | None = Field(default=None, ge=1)
    per_person: bool | None = None
    category_id: str | None = None
    notes: str | None = None
    status: Status | None = None  # applied to every contribution
    packed: bool | None = None  # applied to every contribution
    contributions: list[Contribution] | None = None  # replaces them all
    personal_to: str | None = None  # make it this person's own item; null shares it again


class ContributionPatch(BaseModel):
    """Create or change one person's contribution. Unset fields keep their value
    (or a default: the remaining count, or 1 for a per-person item)."""

    count: int | None = Field(default=None, ge=1)
    status: Status | None = None
    packed: bool | None = None


class TripMealIn(BaseModel):
    """Put a meal in a day slot: a library meal (its ingredients come along) or a new name.

    A new name reuses the library meal of that name, or creates one, so it can be reused.
    """

    day: int = Field(default=0, ge=0)
    slot: MealSlot = MealSlot.DINNER
    meal_id: str | None = None
    new_name: str | None = None
    owner_id: str | None = None
    notes: str = ""


class TripMealPatch(BaseModel):
    display_name: str | None = None
    day: int | None = Field(default=None, ge=0)
    slot: MealSlot | None = None
    owner_id: str | None = None  # null clears the owner
    notes: str | None = None


class IngredientIn(MealIngredient):
    """Add an ingredient to a trip meal. It is also added to the linked library meal."""


class CheckedIn(BaseModel):
    checked: bool


class IngredientPatch(BaseModel):
    name: str | None = None
    amount: str | None = None
    checked: bool | None = None
