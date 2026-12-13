"""CRUD endpoints for library objects: users, categories, supplies, standard sets, meals."""

from fastapi import APIRouter, Query, Response

from .. import services as svc
from ..models import (
    Category,
    CategoryIn,
    CategoryMoveIn,
    CategoryPatch,
    Meal,
    MealIn,
    MealPatch,
    SetEntriesIn,
    SetMoveIn,
    SetSupplyCountIn,
    SetSupplyIn,
    StandardSet,
    StandardSetIn,
    StandardSetPatch,
    RestockedIn,
    RestockIn,
    Supply,
    SupplyIn,
    SupplyPatch,
    TripCategoryIn,
    User,
    UserIn,
    UserPatch,
)
from ..storage import get_db

router = APIRouter(prefix="/api")


@router.get("/revision")
def revision(response: Response) -> dict:
    """What changed, cheaply: clients poll this and refetch only the stale parts.

    `revision` changes on any save/delete, `kinds` per collection and `trips` per trip.
    """
    response.headers["Cache-Control"] = "no-store"
    return get_db().revisions()


# --- Users -------------------------------------------------------------------


@router.get("/users")
def list_users() -> list[User]:
    return get_db().users.all()


@router.post("/users", status_code=201)
def create_user(body: UserIn) -> User:
    return svc.create_user(get_db(), body.display_name, body.email)


@router.get("/users/{user_id}")
def get_user(user_id: str) -> User:
    return svc._require(get_db().users, user_id, "User")


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserPatch) -> User:
    return svc.update_user(get_db(), user_id, body)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: str) -> None:
    svc.delete_user(get_db(), user_id)


# --- Categories --------------------------------------------------------------


@router.get("/categories")
def list_categories() -> list[Category]:
    return get_db().categories.all()


@router.post("/categories", status_code=201)
def create_category(body: CategoryIn) -> Category:
    return svc.create_category(get_db(), body.display_name, body.description)


@router.get("/categories/{category_id}")
def get_category(category_id: str) -> Category:
    return svc._require(get_db().categories, category_id, "Category")


@router.patch("/categories/{category_id}")
def update_category(category_id: str, body: CategoryPatch) -> Category:
    return svc.update_category(get_db(), category_id, body)


@router.delete("/categories/{category_id}", status_code=204)
def delete_category(category_id: str) -> None:
    svc.delete_category(get_db(), category_id)


# --- Supplies ----------------------------------------------------------------


@router.get("/supplies")
def list_supplies(q: str = "", include_archived: bool = Query(False), viewer_id: str | None = None) -> list[Supply]:
    """Library supplies. With viewer_id, other people's own (personal) supplies are left out."""
    key = q.strip().casefold()
    return [
        s
        for s in get_db().supplies.all()
        if (include_archived or not s.archived)
        and key in s.display_name.casefold()
        and (viewer_id is None or svc.visible_to(s, viewer_id))
    ]


@router.post("/supplies", status_code=201)
def create_supply(body: SupplyIn) -> Supply:
    return svc.create_supply(get_db(), body)


@router.get("/supplies/{supply_id}")
def get_supply(supply_id: str) -> Supply:
    return svc._require(get_db().supplies, supply_id, "Supply")


@router.patch("/supplies/{supply_id}")
def update_supply(supply_id: str, body: SupplyPatch) -> Supply:
    return svc.update_supply(get_db(), supply_id, body)


@router.get("/restock")
def restock_list(viewer_id: str | None = None, trip_id: str | None = None, soon_days: int = Query(svc.EXPIRING_SOON_DAYS, ge=0)) -> list[dict]:
    """Supplies to restock: reason "low" (flagged), "expired", or "expiring" within soon_days.

    With trip_id, only supplies on that trip, judged by the trip's last day.
    """
    return [
        {"supply": s, "reason": reason}
        for s, reason in svc.restock_list(get_db(), viewer_id, trip_id, soon_days)
    ]


@router.put("/supplies/{supply_id}/restock")
def flag_restock(supply_id: str, body: RestockIn) -> Supply:
    """Flag a supply as running low / used up."""
    return svc.flag_restock(get_db(), supply_id, body)


@router.delete("/supplies/{supply_id}/restock")
def unflag_restock(supply_id: str) -> Supply:
    """Take the running-low flag off (flagged by mistake)."""
    return svc.unflag_restock(get_db(), supply_id)


@router.post("/supplies/{supply_id}/restocked")
def mark_restocked(supply_id: str, body: RestockedIn | None = None) -> Supply:
    """Fresh stock is in: clears the flag and sets the new expiry date (see RestockedIn)."""
    return svc.mark_restocked(get_db(), supply_id, body)


@router.delete("/supplies/{supply_id}")
def delete_supply(supply_id: str) -> dict[str, bool]:
    return svc.delete_supply(get_db(), supply_id)


# --- Standard sets -----------------------------------------------------------


@router.get("/standard-sets")
def list_standard_sets() -> list[StandardSet]:
    return get_db().standard_sets.all()


@router.post("/standard-sets", status_code=201)
def create_standard_set(body: StandardSetIn) -> StandardSet:
    return svc.create_standard_set(get_db(), body)


@router.post("/standard-sets/from-trip/{trip_id}", status_code=201)
def standard_set_from_trip(trip_id: str, display_name: str | None = None) -> StandardSet:
    return svc.standard_set_from_trip(get_db(), trip_id, display_name)


@router.get("/standard-sets/{set_id}")
def get_standard_set(set_id: str) -> StandardSet:
    return svc._require(get_db().standard_sets, set_id, "Standard set")


@router.patch("/standard-sets/{set_id}")
def update_standard_set(set_id: str, body: StandardSetPatch) -> StandardSet:
    return svc.update_standard_set(get_db(), set_id, body)


# Editing a set in place: rows are (supply_id, category_id) pairs, cards are category ids.


@router.post("/standard-sets/{set_id}/supplies")
def add_set_supply(set_id: str, body: SetSupplyIn) -> StandardSet:
    return svc.add_set_supply(get_db(), set_id, body)


@router.put("/standard-sets/{set_id}/supplies/count")
def set_set_supply_count(set_id: str, body: SetSupplyCountIn) -> StandardSet:
    return svc.set_set_supply_count(get_db(), set_id, body)


@router.post("/standard-sets/{set_id}/supplies/move")
def move_set_supplies(set_id: str, body: SetMoveIn) -> StandardSet:
    return svc.move_set_supplies(get_db(), set_id, body)


@router.post("/standard-sets/{set_id}/supplies/remove")
def remove_set_supplies(set_id: str, body: SetEntriesIn) -> StandardSet:
    return svc.remove_set_supplies(get_db(), set_id, body.entries)


@router.post("/standard-sets/{set_id}/categories")
def add_set_category(set_id: str, body: TripCategoryIn) -> StandardSet:
    return svc.add_set_category(get_db(), set_id, body.category_id, body.new_name)


@router.post("/standard-sets/{set_id}/categories/move")
def move_set_category(set_id: str, body: CategoryMoveIn) -> StandardSet:
    return svc.move_set_category(get_db(), set_id, body.category_id, body.before_id)


@router.delete("/standard-sets/{set_id}/categories/{category_id}")
def remove_set_category(set_id: str, category_id: str) -> StandardSet:
    return svc.remove_set_category(get_db(), set_id, category_id)


@router.delete("/standard-sets/{set_id}", status_code=204)
def delete_standard_set(set_id: str) -> None:
    svc.delete_standard_set(get_db(), set_id)


# --- Meals -------------------------------------------------------------------


@router.get("/meals")
def list_meals() -> list[Meal]:
    return get_db().meals.all()


@router.post("/meals", status_code=201)
def create_meal(body: MealIn) -> Meal:
    return svc.create_meal(get_db(), body)


@router.get("/meals/{meal_id}")
def get_meal(meal_id: str) -> Meal:
    return svc._require(get_db().meals, meal_id, "Meal")


@router.patch("/meals/{meal_id}")
def update_meal(meal_id: str, body: MealPatch) -> Meal:
    return svc.update_meal(get_db(), meal_id, body)


@router.delete("/meals/{meal_id}", status_code=204)
def delete_meal(meal_id: str) -> None:
    svc.delete_meal(get_db(), meal_id)
