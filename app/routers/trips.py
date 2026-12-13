"""Trip endpoints. Every change bumps trip.version and returns the full trip."""

from fastapi import APIRouter

from .. import services as svc
from ..models import (
    CategoryMoveIn,
    CategoryStatusIn,
    CheckedIn,
    CloneIn,
    ContributionPatch,
    ForgottenIn,
    IngredientIn,
    IngredientPatch,
    ItemIn,
    ItemMoveIn,
    ItemRemoveIn,
    ItemPatch,
    Meal,
    NoteIn,
    NotePatch,
    PackedIn,
    ReminderIn,
    Supply,
    Trip,
    TripCategoryIn,
    TripIn,
    TripMealIn,
    TripMealPatch,
    TripPatch,
)
from ..storage import get_db

router = APIRouter(prefix="/api/trips")


@router.get("")
def list_trips() -> list[Trip]:
    return get_db().trips.all()


@router.post("", status_code=201)
def create_trip(body: TripIn) -> Trip:
    return svc.create_trip(get_db(), body)


@router.get("/{trip_id}", response_model=None)
def get_trip(trip_id: str, since: int | None = None) -> Trip | dict[str, bool]:
    trip = svc._require(get_db().trips, trip_id, "Trip")
    if since is not None and since == trip.version:
        return {"changed": False}
    return trip


@router.patch("/{trip_id}")
def update_trip(trip_id: str, body: TripPatch) -> Trip:
    return svc.update_trip(get_db(), trip_id, body)


@router.delete("/{trip_id}", status_code=204)
def delete_trip(trip_id: str) -> None:
    svc.delete_trip(get_db(), trip_id)


@router.post("/{trip_id}/clone", status_code=201)
def clone_trip(trip_id: str, body: CloneIn) -> Trip:
    return svc.clone_trip(get_db(), trip_id, body)


@router.post("/{trip_id}/members/{user_id}")
def add_member(trip_id: str, user_id: str) -> Trip:
    return svc.add_member(get_db(), trip_id, user_id)


@router.delete("/{trip_id}/members/{user_id}")
def remove_member(trip_id: str, user_id: str) -> Trip:
    return svc.remove_member(get_db(), trip_id, user_id)


@router.post("/{trip_id}/categories")
def add_category(trip_id: str, body: TripCategoryIn) -> Trip:
    return svc.add_trip_category(get_db(), trip_id, body.category_id, body.new_name)


@router.post("/{trip_id}/categories/move")
def move_category(trip_id: str, body: CategoryMoveIn) -> Trip:
    return svc.move_trip_category(get_db(), trip_id, body.category_id, body.before_id)


@router.delete("/{trip_id}/categories/{category_id}")
def remove_category(trip_id: str, category_id: str) -> Trip:
    return svc.remove_trip_category(get_db(), trip_id, category_id)


@router.put("/{trip_id}/categories/{category_id}/packed")
def set_category_packed(trip_id: str, category_id: str, body: PackedIn) -> Trip:
    return svc.set_category_packed(get_db(), trip_id, category_id, body.packed, body.viewer_id)


@router.put("/{trip_id}/categories/{category_id}/status")
def set_category_status(trip_id: str, category_id: str, body: CategoryStatusIn) -> Trip:
    return svc.set_category_status(get_db(), trip_id, category_id, body.status, body.viewer_id)


@router.post("/{trip_id}/categories/{category_id}/adopt-defaults")
def adopt_defaults(trip_id: str, category_id: str) -> list[Supply]:
    """Make this card the library default category for the supplies on it."""
    return svc.adopt_trip_categories(get_db(), trip_id, category_id)["updated"]


@router.post("/{trip_id}/items")
def add_item(trip_id: str, body: ItemIn) -> Trip:
    return svc.add_item(get_db(), trip_id, body)


@router.post("/{trip_id}/items/move")
def move_items(trip_id: str, body: ItemMoveIn) -> Trip:
    return svc.move_items(get_db(), trip_id, body)


@router.post("/{trip_id}/items/remove")
def remove_items(trip_id: str, body: ItemRemoveIn) -> Trip:
    """Remove several items at once; they can be put back together with one undo."""
    return svc.delete_items(get_db(), trip_id, body.item_ids)


@router.post("/{trip_id}/removed/{removal_id}/restore")
def restore_removal(trip_id: str, removal_id: str) -> Trip:
    """Undo a removal of items, a category card or a meal (see trip.removed)."""
    return svc.restore_removal(get_db(), trip_id, removal_id)


@router.patch("/{trip_id}/items/{item_id}")
def update_item(trip_id: str, item_id: str, body: ItemPatch) -> Trip:
    return svc.update_item(get_db(), trip_id, item_id, body)


@router.delete("/{trip_id}/items/{item_id}")
def delete_item(trip_id: str, item_id: str) -> Trip:
    return svc.delete_item(get_db(), trip_id, item_id)


@router.put("/{trip_id}/items/{item_id}/contributions/{user_id}")
def set_contribution(trip_id: str, item_id: str, user_id: str, body: ContributionPatch) -> Trip:
    """Claim (part of) an item for a person, or change their claim."""
    return svc.set_contribution(get_db(), trip_id, item_id, user_id, body)


@router.delete("/{trip_id}/items/{item_id}/contributions/{user_id}")
def remove_contribution(trip_id: str, item_id: str, user_id: str) -> Trip:
    return svc.remove_contribution(get_db(), trip_id, item_id, user_id)


@router.post("/{trip_id}/apply-set/{set_id}")
def apply_set(trip_id: str, set_id: str) -> Trip:
    return svc.apply_standard_set(get_db(), trip_id, set_id)


# --- Meal planner ---------------------------------------------------------------


@router.post("/{trip_id}/meals")
def add_meal(trip_id: str, body: TripMealIn) -> Trip:
    """Put a meal in a day slot (a library meal with its ingredients, or a new name)."""
    return svc.add_trip_meal(get_db(), trip_id, body)


@router.patch("/{trip_id}/meals/{meal_id}")
def update_meal(trip_id: str, meal_id: str, body: TripMealPatch) -> Trip:
    return svc.update_trip_meal(get_db(), trip_id, meal_id, body)


@router.delete("/{trip_id}/meals/{meal_id}")
def remove_meal(trip_id: str, meal_id: str) -> Trip:
    return svc.remove_trip_meal(get_db(), trip_id, meal_id)


@router.put("/{trip_id}/meals/{meal_id}/checked")
def set_meal_checked(trip_id: str, meal_id: str, body: CheckedIn) -> Trip:
    """Check or uncheck all of a meal's ingredients."""
    return svc.set_meal_checked(get_db(), trip_id, meal_id, body.checked)


@router.post("/{trip_id}/meals/{meal_id}/ingredients")
def add_ingredient(trip_id: str, meal_id: str, body: IngredientIn) -> Trip:
    """Add an ingredient to the meal's checklist; also saved to the library meal."""
    return svc.add_ingredient(get_db(), trip_id, meal_id, body)


@router.patch("/{trip_id}/meals/{meal_id}/ingredients/{ingredient_id}")
def update_ingredient(trip_id: str, meal_id: str, ingredient_id: str, body: IngredientPatch) -> Trip:
    return svc.update_ingredient(get_db(), trip_id, meal_id, ingredient_id, body)


@router.delete("/{trip_id}/meals/{meal_id}/ingredients/{ingredient_id}")
def remove_ingredient(trip_id: str, meal_id: str, ingredient_id: str) -> Trip:
    return svc.remove_ingredient(get_db(), trip_id, meal_id, ingredient_id)


@router.post("/{trip_id}/meals/{meal_id}/save-to-library")
def save_meal_to_library(trip_id: str, meal_id: str) -> Meal:
    """Overwrite the library meal's name and ingredients with this trip meal's."""
    return svc.save_trip_meal_to_library(get_db(), trip_id, meal_id)


@router.post("/{trip_id}/forgotten")
def log_forgotten(trip_id: str, body: ForgottenIn) -> Trip:
    """What did I forget? Record a supply someone wished they had on this trip."""
    return svc.log_forgotten(get_db(), trip_id, body)


@router.delete("/{trip_id}/forgotten/{entry_id}")
def remove_forgotten(trip_id: str, entry_id: str) -> Trip:
    return svc.remove_forgotten(get_db(), trip_id, entry_id)


@router.get("/{trip_id}/reminders")
def reminders(trip_id: str, viewer_id: str | None = None) -> list[Supply]:
    """Supplies forgotten on other trips that aren't on this one yet."""
    return svc.reminders(get_db(), trip_id, viewer_id)


@router.put("/{trip_id}/reminders")
def skip_reminder(trip_id: str, body: ReminderIn) -> Trip:
    """Stop (skipped=true) or resume reminding this trip about a supply."""
    return svc.skip_reminder(get_db(), trip_id, body.supply_id, body.skipped)


@router.post("/{trip_id}/notes")
def add_note(trip_id: str, body: NoteIn) -> Trip:
    """Add a free-form note to the trip (shown to everyone on it)."""
    return svc.add_note(get_db(), trip_id, body)


@router.patch("/{trip_id}/notes/{note_id}")
def update_note(trip_id: str, note_id: str, body: NotePatch) -> Trip:
    return svc.update_note(get_db(), trip_id, note_id, body)


@router.delete("/{trip_id}/notes/{note_id}")
def remove_note(trip_id: str, note_id: str) -> Trip:
    return svc.remove_note(get_db(), trip_id, note_id)
