"""MCP server exposing the planner to AI agents.

Tools are designed for a model rather than mirroring REST: every reference
accepts a display name *or* a GUID, results use names instead of bare GUIDs,
and item operations are bulk. All writes go through `services`, so browsers
viewing a trip see agent edits on their next poll.

Served in-process at /mcp (streamable HTTP). It must share the process with the
REST API because storage relies on one in-process lock and cache.
"""

import hmac
import os
from collections.abc import Callable
from datetime import date, timedelta
from functools import wraps
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from . import services as svc
from .models import (
    UNCATEGORIZED_ID,
    CloneIn,
    ContributionPatch,
    ForgottenIn,
    IngredientIn,
    IngredientPatch,
    ItemIn,
    ItemMoveIn,
    ItemPatch,
    MealSlot,
    NoteIn,
    NotePatch,
    RestockedIn,
    RestockIn,
    SetEntryRef,
    SetMoveIn,
    SetSupplyCountIn,
    SetSupplyIn,
    StandardSetIn,
    StandardSetPatch,
    Status,
    SupplyIn,
    SupplyPatch,
    Trip,
    TripIn,
    TripItem,
    TripMeal,
    TripMealIn,
    TripNote,
    TripPatch,
)
from .storage import Database, Repository, get_db

INSTRUCTIONS = """\
Trip Supply Planner: a shared library of users, categories, supplies and standard sets,
composed into trips. Each trip item is a library supply with a target count (or one per
member when per_person) and contributions: who brings how many, each with its own status
(needed = still to buy, owned) and packed flag. Several people can share one item, e.g.
Alice brings 4 of 6 water jugs and Bob 2. A personal item (personal_to) is one person's
own, shown only to them in the app; the rest of the list is shared. Library supplies can be
personal too (personal_to): only their owner sees them, and adding one to a trip always makes
it that person's own item. Refer to anything by display name or id. Typical flow:
list_trips / get_trip to orient, search_library to reuse existing supplies and standard sets,
then add_items / update_items in bulk. trip_gaps shows what still needs attention, including
supplies forgotten on earlier trips. log_forgotten records what someone wished they'd brought;
get_forgotten shows the log and reminders, skip_reminders silences one. Removals can be undone:
recently_removed lists them, undo_removal puts one back. Pass viewer to get_trip /
trip_gaps / search_library to see things as one person does (without other people's personal
items and supplies).
Trips also have a meal plan: meals in day slots (breakfast/lunch/dinner), each with an owner
and an ingredient checklist (checked = taken care of). get_meals lists them and the unchecked
("missing") ingredients; add_meals and check_ingredients change them.
Trip notes are free-form text everyone on the trip shares (gate codes, directions, who's
driving): get_trip_notes reads them; add_trip_note, update_trip_note (edit text, pin) and
remove_trip_note change them. Pinned notes come first.
Replenishment: a library supply can be flagged as running low / used up (restock), and can
have an expiry date for its current stock (expires_on). get_restock_list shows what to
restock (optionally for one trip, judged by its last day); flag_restock flags (or unflags)
supplies, mark_restocked clears the flag once fresh stock is in and sets the new expiry date.
trip_gaps lists needs_restock for items on the trip.
Standard sets are reusable bundles of cards and supplies (e.g. "Car camping basics") that
apply_standard_set merges into a trip: get_standard_set shows one; create_standard_set,
add_to_standard_set, update_standard_set_items, remove_from_standard_set and
update_standard_set (rename, reorder cards) edit it.
People watching the trip in a browser see your changes within a few seconds."""

mcp = MCPServer("supply-planner", title="Trip Supply Planner", instructions=INSTRUCTIONS)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
REMOVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)


def _tool_errors[F: Callable[..., Any]](fn: F) -> F:
    """Turn domain errors into ToolErrors so the model sees the message."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (svc.NotFound, svc.Invalid) as e:
            raise ToolError(str(e)) from e
        except ValidationError as e:
            raise ToolError("; ".join(err["msg"] for err in e.errors())) from e

    return wrapper  # type: ignore[return-value]


# --- Name/id resolution --------------------------------------------------------


def _resolve[T: BaseModel](repo: Repository[T], ref: str, label: str) -> T:
    ref = ref.strip()
    if obj := repo.get(ref):
        return obj
    key = ref.casefold()
    matches = [o for o in repo.all() if o.display_name.casefold() == key]
    if not matches:
        matches = [o for o in repo.all() if key in o.display_name.casefold()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ToolError(f"No {label} matches '{ref}'.")
    names = ", ".join(f"'{m.display_name}' ({m.id})" for m in matches[:10])
    raise ToolError(f"'{ref}' matches several {label}s: {names}. Use the exact name or id.")


def _resolve_exact[T: BaseModel](repo: Repository[T], ref: str, label: str) -> T:
    """Like `_resolve` without the partial-name fallback, for deletes that can't be undone."""
    ref = ref.strip()
    if obj := repo.get(ref):
        return obj
    key = ref.casefold()
    matches = [o for o in repo.all() if o.display_name.casefold() == key and not getattr(o, "archived", False)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ToolError(f"No {label} is named '{ref}'.")
    ids = ", ".join(m.id for m in matches)
    raise ToolError(f"Several {label} entries are named '{ref}': {ids}. Use the id.")


def _trip(db: Database, ref: str) -> Trip:
    return _resolve(db.trips, ref, "trip")


def _user_id(db: Database, ref: str | None) -> str | None:
    if ref is None or ref.strip().lower() in ("", "none", "nobody", "unassigned"):
        return None
    return _resolve(db.users, ref, "user").id


def _category_id(db: Database, ref: str) -> str:
    """Resolve a category by id/exact name, creating it when the name is new."""
    if obj := db.categories.get(ref.strip()):
        return obj.id
    return svc.find_or_create_category(db, ref).id


def _item(db: Database, trip: Trip, ref: str) -> str:
    """Resolve a trip item by item id or by its supply's name."""
    if any(i.id == ref for i in trip.items):
        return ref
    key = ref.strip().casefold()
    matches = [i for i in trip.items if _name(db.supplies, i.supply_id).casefold() == key]
    if len(matches) == 1:
        return matches[0].id
    if not matches:
        raise ToolError(f"No item named '{ref}' on trip '{trip.display_name}'.")
    raise ToolError(
        f"'{ref}' appears {len(matches)} times on this trip; use an item id: "
        + ", ".join(f"{m.id} (category: {_name(db.categories, m.category_id)})" for m in matches)
    )


def _name(repo: Repository[Any], obj_id: str | None) -> str:
    obj = repo.get(obj_id) if obj_id else None
    return obj.display_name if obj else "(deleted)"


# --- Presentation --------------------------------------------------------------


def _missing_people(db: Database, trip: Trip, item: TripItem) -> list[str]:
    """Members without their own one of a per-person item."""
    if not item.per_person:
        return []
    return [_name(db.users, m) for m in trip.member_ids if not item.contribution(m)]


def _item_view(db: Database, trip: Trip, item: TripItem) -> dict[str, Any]:
    members = len(trip.member_ids)
    target = item.target(members)
    return {
        "id": item.id,
        "name": _name(db.supplies, item.supply_id),
        "target": target,
        **({"per_person": True} if item.per_person else {}),
        **({"personal_to": _name(db.users, item.personal_to)} if item.personal_to else {}),
        "covered": item.covered(),
        "short": max(0, target - item.covered()),
        "packed": item.fully_packed(members),
        "bringing": [
            {"who": _name(db.users, c.owner_id), "count": c.count, "status": c.status.value, "packed": c.packed}
            for c in item.contributions
        ],
        **({"notes": item.notes} if item.notes else {}),
    }


_SLOT_ORDER = {s: n for n, s in enumerate(MealSlot)}


def _sorted_meals(trip: Trip) -> list[TripMeal]:
    return sorted(trip.meals, key=lambda m: (m.day, _SLOT_ORDER[m.slot]))


def _meal_where(trip: Trip, meal: TripMeal) -> dict[str, Any]:
    """Day number (1-based), its date when the trip has a start date, and the slot."""
    when = (trip.start_date + timedelta(days=meal.day)).isoformat() if trip.start_date else None
    return {"day": meal.day + 1, **({"date": when} if when else {}), "slot": meal.slot.value}


def _meal_view(db: Database, trip: Trip, meal: TripMeal, only_missing: bool = False) -> dict[str, Any]:
    ingredients = [x for x in meal.ingredients if not (only_missing and x.checked)]
    return {
        "id": meal.id,
        "name": meal.display_name,
        **_meal_where(trip, meal),
        "owner": _name(db.users, meal.owner_id) if meal.owner_id else None,
        **({"notes": meal.notes} if meal.notes else {}),
        "ingredients": [
            {"id": x.id, "name": x.name, **({"amount": x.amount} if x.amount else {}), "checked": x.checked}
            for x in ingredients
        ],
        "missing": sum(not x.checked for x in meal.ingredients),
    }


def _missing_ingredients(db: Database, trip: Trip) -> list[dict[str, Any]]:
    """Every unchecked ingredient, with the meal it is for and who owns that meal."""
    return [
        {
            "ingredient": x.name,
            **({"amount": x.amount} if x.amount else {}),
            "meal": m.display_name,
            **_meal_where(trip, m),
            "owner": _name(db.users, m.owner_id) if m.owner_id else None,
        }
        for m in _sorted_meals(trip)
        for x in m.ingredients
        if not x.checked
    ]


def _note_view(db: Database, note: TripNote) -> dict[str, Any]:
    return {
        "id": note.id,
        "text": note.text,
        **({"pinned": True} if note.pinned else {}),
        "by": _name(db.users, note.by) if note.by else None,
        "created_at": note.created_at.isoformat(),
        **(
            {"updated_at": note.updated_at.isoformat(), **({"updated_by": _name(db.users, note.updated_by)} if note.updated_by else {})}
            if note.updated_at
            else {}
        ),
    }


def _trip_view(db: Database, trip: Trip) -> dict[str, Any]:
    categories = []
    for cid in trip.category_ids:
        items = [_item_view(db, trip, i) for i in trip.items if i.category_id == cid]
        categories.append({"category": _name(db.categories, cid), "items": items})
    meals = [_meal_view(db, trip, m) for m in _sorted_meals(trip)]
    total = len(trip.items)
    members = len(trip.member_ids)
    return {
        "id": trip.id,
        "name": trip.display_name,
        "description": trip.description,
        "start_date": trip.start_date.isoformat() if trip.start_date else None,
        "end_date": trip.end_date.isoformat() if trip.end_date else None,
        "members": [_name(db.users, m) for m in trip.member_ids],
        "totals": {
            "items": total,
            "packed": sum(i.fully_packed(members) for i in trip.items),
            "short": sum(i.covered() < i.target(members) for i in trip.items),
            "to_buy": sum(c.status == Status.NEEDED for i in trip.items for c in i.contributions),
            **(
                {"meals": len(trip.meals), "missing_ingredients": sum(not x.checked for m in trip.meals for x in m.ingredients)}
                if trip.meals
                else {}
            ),
        },
        **({"notes": [_note_view(db, n) for n in svc.sorted_notes(trip)]} if trip.notes else {}),
        "categories": categories,
        **({"meals": meals} if meals else {}),
        **(
            {"forgotten": [_name(db.supplies, f.supply_id) for f in trip.forgotten]}
            if trip.forgotten
            else {}
        ),
    }


def trip_markdown(db: Database, trip: Trip) -> str:
    view = _trip_view(db, trip)
    dates = " → ".join(d for d in (view["start_date"], view["end_date"]) if d)
    lines = [f"# {trip.display_name}", ""]
    if dates:
        lines.append(f"Dates: {dates}")
    lines.append(f"Members: {', '.join(view['members']) or 'none'}")
    t = view["totals"]
    lines += [f"Packed {t['packed']}/{t['items']} · {t['short']} short · {t['to_buy']} to buy", ""]
    if view.get("notes"):
        lines.append("## Notes")
        for n in view["notes"]:
            head = f"- {'📌 ' if n.get('pinned') else ''}{n['by'] or 'Someone'}:"
            body = n["text"].splitlines() or [""]
            lines.append(f"{head} {body[0]}")
            lines += [f"  {line}" for line in body[1:]]
        lines.append("")
    for cat in view["categories"]:
        lines.append(f"## {cat['category']}")
        for i in cat["items"]:
            box = "x" if i["packed"] else " "
            each = " (one per person)" if i.get("per_person") else f" (personal, {i['personal_to']})" if i.get("personal_to") else ""
            who = ", ".join(
                f"{b['who']}{f' ×{b['count']}' if b['count'] > 1 else ''} ({'packed' if b['packed'] else b['status']})"
                for b in i["bringing"]
            )
            lines.append(f"- [{box}] {i['name']}{each} {i['covered']}/{i['target']} — {who or 'unclaimed'}")
        if not cat["items"]:
            lines.append("- (empty)")
        lines.append("")
    if view.get("meals"):
        lines.append("## Meals")
        for m in view["meals"]:
            owner = f" — {m['owner']}" if m.get("owner") else ""
            when = f" ({m['date']})" if m.get("date") else ""
            lines.append(f"- Day {m['day']}{when} {m['slot']}: {m['name']}{owner}")
            for x in m["ingredients"]:
                amount = f" ({x['amount']})" if x.get("amount") else ""
                lines.append(f"  - [{'x' if x['checked'] else ' '}] {x['name']}{amount}")
        lines.append("")
    return "\n".join(lines)


# --- Read tools ----------------------------------------------------------------


@mcp.tool(annotations=READ)
@_tool_errors
def list_trips() -> list[dict[str, Any]]:
    """List all trips with dates, members and packing progress."""
    db = get_db()
    out = []
    for trip in db.trips.all():
        view = _trip_view(db, trip)
        view.pop("categories")
        view.pop("meals", None)  # counted in totals; get_meals has the detail
        if notes := view.pop("notes", None):  # get_trip_notes has the text
            view["note_count"] = len(notes)
        out.append(view)
    return out


def _as_seen_by(db: Database, trip: Trip, viewer: str | None) -> Trip:
    """The trip without other people's personal items, when a viewer is given."""
    if viewer is None:
        return trip
    viewer_id = _user_id(db, viewer)
    return trip.model_copy(update={"items": [i for i in trip.items if i.personal_to in (None, viewer_id)]})


@mcp.tool(annotations=READ)
@_tool_errors
def get_trip(trip: str, viewer: str | None = None) -> dict[str, Any]:
    """Get a trip's members and every item grouped by category (name or id).

    viewer: see the trip as this person does in the app (name or id): other people's
    personal items are left out. Without it, everything is listed.
    """
    db = get_db()
    return _trip_view(db, _as_seen_by(db, _trip(db, trip), viewer))


@mcp.tool(annotations=READ)
@_tool_errors
def get_meals(trip: str, only_missing: bool = False, owner: str | None = None) -> dict[str, Any]:
    """A trip's meal plan, in day and slot order, and the ingredients still missing.

    Each meal has its day (1-based, plus the date when the trip has a start date), slot
    (breakfast/lunch/dinner), owner and ingredient checklist; checked means taken care of.
    missing_ingredients is every unchecked ingredient as a flat shopping list.
    only_missing: leave checked ingredients out of each meal (and fully checked meals out).
    owner: only that person's meals (name or id).
    """
    db = get_db()
    t = _trip(db, trip)
    owner_id = _user_id(db, owner)
    meals = [m for m in _sorted_meals(t) if owner is None or m.owner_id == owner_id]
    views = [_meal_view(db, t, m, only_missing) for m in meals]
    if only_missing:
        views = [v for v in views if v["missing"]]
    missing = [x for x in _missing_ingredients(db, t) if owner is None or x["owner"] == (_name(db.users, owner_id) if owner_id else None)]
    return {"trip": t.display_name, "meals": views, "missing_ingredients": missing}


@mcp.tool(annotations=READ)
@_tool_errors
def search_library(
    kind: Literal["users", "categories", "supplies", "standard_sets", "meals"],
    query: str = "",
    trip: str | None = None,
    exclude_in_trip: bool = False,
    viewer: str | None = None,
) -> list[dict[str, Any]]:
    """Search the reusable library. Empty query lists everything of that kind.

    Reuse existing supplies, standard sets and meals before inventing new ones.
    For supplies, pass `trip` to mark those already on it (`in_trip: true`), or also set
    `exclude_in_trip` to list only supplies the trip doesn't have yet, e.g. when
    suggesting additions. Adding a supply that is already on a card raises its count.
    viewer: see the library as this person does (name or id): other people's personal
    supplies (and, with a trip, their personal items) are left out. Personal supplies are
    marked with personal_to.
    """
    db = get_db()
    key = query.strip().casefold()
    viewer_id = _user_id(db, viewer)
    if exclude_in_trip and not trip:
        raise svc.Invalid("exclude_in_trip needs a trip")
    in_trip = {i.supply_id for i in _as_seen_by(db, _trip(db, trip), viewer).items} if trip else set()

    def hit(name: str) -> bool:
        return key in name.casefold()

    if kind == "users":
        return [{"id": u.id, "name": u.display_name, "email": u.email} for u in db.users.all() if hit(u.display_name)]
    if kind == "categories":
        return [{"id": c.id, "name": c.display_name, "description": c.description} for c in db.categories.all() if hit(c.display_name)]
    if kind == "supplies":
        return [
            {
                "id": s.id,
                "name": s.display_name,
                "default_category": _name(db.categories, s.default_category_id),
                "default_count": s.default_count,
                **({"per_person": True} if s.per_person else {}),
                **({"personal_to": _name(db.users, s.personal_to)} if s.personal_to else {}),
                **({"notes": s.notes} if s.notes else {}),
                **_restock_fields(db, s),
                **({"in_trip": True} if s.id in in_trip else {}),
            }
            for s in db.supplies.all()
            if not s.archived
            and hit(s.display_name)
            and (viewer is None or svc.visible_to(s, viewer_id))
            and not (exclude_in_trip and s.id in in_trip)
        ]
    if kind == "meals":
        return [
            {
                "id": m.id,
                "name": m.display_name,
                **({"notes": m.description} if m.description else {}),
                "ingredients": [{"name": x.name, **({"amount": x.amount} if x.amount else {})} for x in m.ingredients],
            }
            for m in db.meals.all()
            if hit(m.display_name)
        ]
    return [
        {
            "id": s.id,
            "name": s.display_name,
            "description": s.description,
            "supplies": [
                {"name": _name(db.supplies, x.supply_id), "category": _name(db.categories, x.category_id), "count": x.count}
                for x in s.supplies
            ],
        }
        for s in db.standard_sets.all()
        if hit(s.display_name)
    ]


@mcp.tool(annotations=READ)
@_tool_errors
def trip_gaps(trip: str, viewer: str | None = None) -> dict[str, Any]:
    """What still needs attention on a trip.

    short: items nobody (or not enough people) has claimed; per-person items list who is missing.
    to_buy: claims whose owner still has to get the item. unpacked: claims not packed yet.
    bringing_by_person: each member's packing list.
    forgotten_before: supplies someone forgot on another trip that aren't on this one yet.
    missing_ingredients: meal ingredients not checked off yet (see get_meals for the plan).
    meals_without_owner: meals nobody owns yet.
    needs_restock: supplies on the trip flagged as running low, expired by the trip's last
    day, or expiring soon after (see get_restock_list).
    viewer: only count that person's personal items, not other people's (as in the app).
    """
    db = get_db()
    t = _as_seen_by(db, _trip(db, trip), viewer)
    members = len(t.member_ids)
    short = []
    to_buy: list[str] = []
    unpacked: list[str] = []
    by_person: dict[str, list[str]] = {_name(db.users, m): [] for m in t.member_ids}
    for i in t.items:
        name = _name(db.supplies, i.supply_id)
        if (missing := i.target(members) - i.covered()) > 0:
            entry = {"name": name, "category": _name(db.categories, i.category_id), "missing": missing}
            if i.per_person:
                entry["missing_people"] = _missing_people(db, t, i)
            short.append(entry)
        for c in i.contributions:
            who = _name(db.users, c.owner_id)
            label = f"{name} ×{c.count}" if c.count > 1 else name
            if c.status == Status.NEEDED:
                to_buy.append(f"{label} ({who})")
            if not c.packed:
                unpacked.append(f"{label} ({who})")
            by_person.setdefault(who, []).append(f"{label} ({'packed' if c.packed else c.status.value})")
    return {
        "trip": t.display_name,
        "short": short,
        "to_buy": to_buy,
        "unpacked": unpacked,
        "empty_categories": [_name(db.categories, c) for c in t.category_ids if not any(i.category_id == c for i in t.items)],
        "bringing_by_person": by_person,
        "forgotten_before": [s.display_name for s in svc.reminders(db, t.id, _user_id(db, viewer))],
        "missing_ingredients": [
            f"{x['ingredient']}{f' ({x['amount']})' if x.get('amount') else ''} — {x['meal']}, day {x['day']} {x['slot']}"
            f"{f' ({x['owner']})' if x['owner'] else ''}"
            for x in _missing_ingredients(db, t)
        ],
        "meals_without_owner": [
            f"{m.display_name} (day {m.day + 1} {m.slot.value})" for m in _sorted_meals(t) if not m.owner_id
        ],
        "needs_restock": [
            f"{sup.display_name} ({_restock_label(sup, reason)})"
            for sup, reason in svc.restock_list(db, _user_id(db, viewer), t.id)
        ],
    }


# --- Trip write tools ----------------------------------------------------------


class ItemSpec(BaseModel):
    name: str = Field(description="Supply name; reuses the library supply or creates a new one")
    category: str | None = Field(None, description="Category name or id; created if new. Defaults to the supply's default category")
    count: int | None = Field(None, ge=1, description="How many are needed. Defaults to the supply's default count")
    per_person: bool | None = Field(None, description="One per trip member instead of a fixed count. Defaults to the supply's setting")
    owner: str | None = Field(None, description="User name or id who brings it (all of it, or their one for per-person); joins the trip")
    status: Literal["needed", "owned"] = Field("needed", description="Whether the owner still has to get it")
    personal: bool = Field(False, description="The owner's own item, shown only to them in the app (needs owner)")


class Share(BaseModel):
    who: str = Field(description="User name or id; joins the trip automatically")
    count: int | None = Field(None, ge=0, description="How many they bring; 0 drops their claim. New claims default to what is still missing")
    status: Literal["needed", "owned"] | None = None
    packed: bool | None = None


class ItemChange(BaseModel):
    item: str = Field(description="Item id, or the supply name if it appears once on the trip")
    count: int | None = Field(None, ge=1, description="How many are needed in total")
    per_person: bool | None = None
    category: str | None = Field(None, description="Move to this category (name or id; created if new)")
    notes: str | None = None
    packed: bool | None = Field(None, description="Pack or unpack every claim on the item")
    status: Literal["needed", "owned"] | None = Field(None, description="Set every claim on the item")
    bringing: list[Share] | None = Field(None, description="Add or change claims; people not listed keep theirs")
    personal_to: str | None = Field(None, description="Make it this user's own item (name or id), shown only to them; \"\" shares it again")


@mcp.tool(annotations=WRITE)
@_tool_errors
def create_trip(
    name: str,
    description: str = "",
    start_date: date | None = None,
    end_date: date | None = None,
    members: list[str] | None = None,
    template_trip: str | None = None,
    standard_sets: list[str] | None = None,
) -> dict[str, Any]:
    """Create a trip, optionally copying another trip as a template and applying standard sets.

    A template copy keeps the template's members, categories and items (statuses kept,
    owners cleared, everything unpacked).
    """
    db = get_db()
    with db.lock:
        member_ids = [_resolve(db.users, m, "user").id for m in members or []]
        set_ids = [_resolve(db.standard_sets, s, "standard set").id for s in standard_sets or []]
        if template_trip:
            source = _trip(db, template_trip)
            t = svc.clone_trip(db, source.id, CloneIn(display_name=name, keep_members=True))
            patch = {"start_date": start_date, "end_date": end_date}
            if description:
                patch["description"] = description
            t = svc.update_trip(db, t.id, TripPatch(**patch))
            for uid in member_ids:
                t = svc.add_member(db, t.id, uid)
        else:
            t = svc.create_trip(
                db,
                TripIn(display_name=name, description=description, start_date=start_date, end_date=end_date, member_ids=member_ids),
            )
        for sid in set_ids:
            t = svc.apply_standard_set(db, t.id, sid)
        return _trip_view(db, t)


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_trip(
    trip: str,
    name: str | None = None,
    description: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    add_members: list[str] | None = None,
    remove_members: list[str] | None = None,
) -> dict[str, Any]:
    """Rename a trip, change its description or dates, or add/remove members.

    Removing a member drops their claims on this trip.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        fields = {"display_name": name, "description": description, "start_date": start_date, "end_date": end_date}
        patch = {k: v for k, v in fields.items() if v is not None}
        if patch:
            t = svc.update_trip(db, t.id, TripPatch(**patch))
        for m in add_members or []:
            t = svc.add_member(db, t.id, _resolve(db.users, m, "user").id)
        for m in remove_members or []:
            t = svc.remove_member(db, t.id, _resolve(db.users, m, "user").id)
        return _trip_view(db, t)


@mcp.tool(annotations=WRITE)
@_tool_errors
def add_categories(trip: str, categories: list[str]) -> dict[str, Any]:
    """Add category cards to a trip by name or id. New names are created in the library."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        for c in categories:
            t = svc.add_trip_category(db, t.id, _category_id(db, c), None)
        return _trip_view(db, t)


@mcp.tool(annotations=WRITE)
@_tool_errors
def add_items(trip: str, items: list[ItemSpec]) -> dict[str, Any]:
    """Add supplies to a trip in bulk. Unknown supplies and categories are added to the library.

    A supply appears once per category. Adding it again raises the existing item's count
    by `count` (default: the supply's default count) instead of making a second row; with
    an owner, that person's claim grows by the same amount.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        for spec in items:
            category_id = _category_id(db, spec.category) if spec.category else None
            # A name goes through find-or-create, which also restores archived supplies.
            by_id = spec.name in db.supplies
            body = ItemIn(
                supply_id=spec.name if by_id else None,
                new_name=None if by_id else spec.name,
                category_id=category_id,
                count=spec.count,
                per_person=spec.per_person,
                status=Status(spec.status),
                owner_id=_user_id(db, spec.owner),
                personal=spec.personal,
            )
            t = svc.add_item(db, t.id, body)
        return _trip_view(db, t)


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_items(trip: str, changes: list[ItemChange]) -> dict[str, Any]:
    """Change items in bulk: target count, per-person, category, notes, and who brings how many.

    Split an item between people with `bringing`, e.g. [{"who": "Alice", "count": 4}, {"who": "Bob", "count": 2}].
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        for ch in changes:
            item_id = _item(db, t, ch.item)
            patch: dict[str, Any] = {}
            for key in ("count", "per_person", "packed", "notes"):
                if getattr(ch, key) is not None:
                    patch[key] = getattr(ch, key)
            if ch.status is not None:
                patch["status"] = Status(ch.status)
            if ch.category is not None:
                patch["category_id"] = _category_id(db, ch.category)
            if ch.personal_to is not None:
                patch["personal_to"] = _user_id(db, ch.personal_to)
            if patch:
                t = svc.update_item(db, t.id, item_id, ItemPatch(**patch))
            for share in ch.bringing or []:
                user_id = _resolve(db.users, share.who, "user").id
                if share.count == 0:
                    t = svc.remove_contribution(db, t.id, item_id, user_id)
                    continue
                claim = ContributionPatch(
                    count=share.count,
                    status=Status(share.status) if share.status else None,
                    packed=share.packed,
                )
                t = svc.set_contribution(db, t.id, item_id, user_id, claim)
        return _trip_view(db, t)


@mcp.tool(annotations=WRITE)
@_tool_errors
def move_items(trip: str, items: list[str], before: str | None = None, category: str | None = None) -> dict[str, Any]:
    """Reorder items, or move them to a position in another category.

    items: item ids or supply names that appear once; they keep their relative order.
    before: the item to place them in front of; omit to put them at the end of the category.
    category: target category (name or id; created if new). Defaults to the category
    of `before`, else of the first item.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        item_ids = [_item(db, t, ref) for ref in items]
        before_id = _item(db, t, before) if before else None
        if category:
            category_id = _category_id(db, category)
        else:
            anchor = before_id or item_ids[0]
            category_id = next(i.category_id for i in t.items if i.id == anchor)
        return _trip_view(db, svc.move_items(db, t.id, ItemMoveIn(item_ids=item_ids, category_id=category_id, before_id=before_id)))


@mcp.tool(annotations=WRITE)
@_tool_errors
def move_category(trip: str, category: str, before: str | None = None) -> dict[str, Any]:
    """Reorder a trip's category cards: put `category` in front of `before`, or last if omitted."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        cid = _resolve(db.categories, category, "category").id
        before_id = _resolve(db.categories, before, "category").id if before else None
        return _trip_view(db, svc.move_trip_category(db, t.id, cid, before_id))


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_category_items(
    trip: str,
    category: str,
    status: Literal["owned", "needed"] | None = None,
    packed: bool | None = None,
    viewer: str | None = None,
) -> dict[str, Any]:
    """Change every claim on one category card at once, like the card's "..." menu.

    status "owned" marks everything on the card as had (packed claims stay packed);
    "needed" marks it all as still to get (and unpacks it). packed packs or unpacks every claim.
    Unclaimed items are left alone. Personal items are only touched when `viewer` is their owner.
    """
    if status is None and packed is None:
        raise ToolError("Give status and/or packed.")
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        cid = _resolve(db.categories, category, "category").id
        if cid not in t.category_ids:
            raise ToolError(f"{_name(db.categories, cid)} is not on this trip.")
        viewer_id = _user_id(db, viewer)
        if status is not None:
            t = svc.set_category_status(db, t.id, cid, Status(status), viewer_id)
        if packed is not None:
            t = svc.set_category_packed(db, t.id, cid, packed, viewer_id)
        return _trip_view(db, t)


@mcp.tool(annotations=REMOVE)
@_tool_errors
def remove_items(trip: str, items: list[str]) -> dict[str, Any]:
    """Remove items from a trip (item ids, or supply names that appear once). The library is unchanged.

    The removal can be undone with undo_removal (its id is in the result as removal_id).
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        ids = list(dict.fromkeys(_item(db, t, ref) for ref in items))
        return _removed_view(db, svc.delete_items(db, t.id, ids))


@mcp.tool(annotations=REMOVE)
@_tool_errors
def remove_category_from_trip(trip: str, category: str) -> dict[str, Any]:
    """Remove a category card and all of its items from a trip. The library is unchanged.

    The removal can be undone with undo_removal (its id is in the result as removal_id).
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        cid = _resolve(db.categories, category, "category").id
        return _removed_view(db, svc.remove_trip_category(db, t.id, cid))


def _removed_view(db: Database, trip: Trip) -> dict[str, Any]:
    """The trip after a removal, plus the id that undo_removal takes to put it back."""
    return {**_trip_view(db, trip), **({"removal_id": trip.removed[-1].id} if trip.removed else {})}


@mcp.tool(annotations=READ)
@_tool_errors
def recently_removed(trip: str) -> list[dict[str, Any]]:
    """What was recently taken off a trip (items, category cards, meals), newest first.

    Each entry is one removal (e.g. a card with its items, or a batch of items); pass its id
    to undo_removal to put it all back. A trip remembers its last 10 removals.
    """
    db = get_db()
    t = _trip(db, trip)
    return [
        {
            "id": r.id,
            "at": r.at.isoformat(timespec="seconds"),
            **({"categories": [_name(db.categories, c) for c in r.category_ids]} if r.category_ids else {}),
            **(
                {"items": [{"name": _name(db.supplies, i.supply_id), "category": _name(db.categories, i.category_id)} for i in r.items]}
                if r.items
                else {}
            ),
            **({"meals": [m.display_name for m in r.meals]} if r.meals else {}),
        }
        for r in reversed(t.removed)
    ]


@mcp.tool(annotations=WRITE)
@_tool_errors
def undo_removal(trip: str, removal: str | None = None) -> dict[str, Any]:
    """Put back items, category cards or meals that were removed from a trip, where they were.

    removal: an id from recently_removed (or a remove tool's removal_id); default the latest.
    Things whose supply, category or person has since been deleted from the library are skipped.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        return _trip_view(db, svc.restore_removal(db, t.id, removal))


@mcp.tool(annotations=READ)
@_tool_errors
def get_forgotten(trip: str, viewer: str | None = None) -> dict[str, Any]:
    """What did I forget? on a trip.

    logged: what people said they forgot on this trip (who, when).
    reminders: supplies forgotten on other trips that aren't on this one, with those trips.
    skipped: reminders this trip chose to ignore (skip_reminders undoes that).
    viewer: leave other people's personal supplies out of reminders (name or id).
    """
    db = get_db()
    t = _trip(db, trip)
    viewer_id = _user_id(db, viewer)
    elsewhere = svc.forgotten_elsewhere(db, t.id)
    return {
        "trip": t.display_name,
        "logged": [
            {
                "id": f.id,
                "name": _name(db.supplies, f.supply_id),
                **({"by": _name(db.users, f.by)} if f.by else {}),
                "at": f.at.isoformat(),
            }
            for f in t.forgotten
        ],
        "reminders": [
            {"name": s.display_name, "forgotten_on": [x.display_name for x in elsewhere.get(s.id, [])]}
            for s in svc.reminders(db, t.id, viewer_id)
        ],
        "skipped": [_name(db.supplies, sid) for sid in t.skipped_reminders],
    }


@mcp.tool(annotations=WRITE)
@_tool_errors
def log_forgotten(trip: str, items: list[str], who: str | None = None) -> dict[str, Any]:
    """What did I forget? Record supplies someone wished they had brought on a trip.

    Unknown names are added to the library. Future trips are reminded about them
    (trip_gaps.forgotten_before), and trips cloned from this one include them.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        by = _user_id(db, who)
        for name in items:
            by_id = name in db.supplies
            t = svc.log_forgotten(db, t.id, ForgottenIn(supply_id=name if by_id else None, new_name=None if by_id else name, by=by))
        return _trip_view(db, t)


@mcp.tool(annotations=REMOVE)
@_tool_errors
def unlog_forgotten(trip: str, items: list[str]) -> dict[str, Any]:
    """Take entries off a trip's "What did I forget?" log (supply names, or entry ids from get_forgotten)."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        for ref in items:
            key = ref.strip().casefold()
            entry = next(
                (f for f in t.forgotten if f.id == ref or _name(db.supplies, f.supply_id).casefold() == key), None
            )
            if entry is None:
                raise ToolError(f"'{ref}' isn't logged as forgotten on '{t.display_name}'.")
            t = svc.remove_forgotten(db, t.id, entry.id)
        return get_forgotten(t.id)


@mcp.tool(annotations=WRITE)
@_tool_errors
def skip_reminders(trip: str, items: list[str], skipped: bool = True) -> dict[str, Any]:
    """Stop (or with skipped=false, resume) reminding a trip about supplies forgotten on other trips."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        for ref in items:
            supply = _resolve(db.supplies, ref, "supply")
            t = svc.skip_reminder(db, t.id, supply.id, skipped)
        return get_forgotten(t.id)


@mcp.tool(annotations=WRITE)
@_tool_errors
def apply_standard_set(trip: str, standard_set: str) -> dict[str, Any]:
    """Merge a standard set into a trip. Supplies already in the same category are skipped."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        sid = _resolve(db.standard_sets, standard_set, "standard set").id
        return _trip_view(db, svc.apply_standard_set(db, t.id, sid))


@mcp.tool(annotations=WRITE)
@_tool_errors
def save_trip_as_standard_set(trip: str, name: str) -> dict[str, Any]:
    """Save a trip's categories and supplies as a reusable standard set."""
    db = get_db()
    with db.lock:
        sset = svc.standard_set_from_trip(db, _trip(db, trip).id, name)
        return {"id": sset.id, "name": sset.display_name, "supplies": len(sset.supplies), "categories": len(sset.category_ids)}


# --- Standard set tools ------------------------------------------------------------


class SetItemSpec(BaseModel):
    name: str = Field(description="Supply name or id; reuses the library supply or creates a new one")
    category: str | None = Field(None, description="Card (category name or id); created if new. Defaults to the supply's default category")
    count: int | None = Field(None, ge=1, description="How many a trip needs. Defaults to the supply's default count")


class SetItemChange(BaseModel):
    item: str = Field(description="Supply name or id of a row on the set")
    category: str | None = Field(None, description="The card it is on, when the supply is on more than one")
    count: int | None = Field(None, ge=1, description="New count")
    move_to: str | None = Field(None, description="Move it to this card (category name or id; created if new)")


class SetItemRef(BaseModel):
    item: str = Field(description="Supply name or id of a row on the set")
    category: str | None = Field(None, description="The card it is on, when the supply is on more than one")


def _set_row(db: Database, sset: Any, item: str, category: str | None = None) -> SetEntryRef:
    """Resolve a row of a set by its supply (name or id), narrowed by card when given."""
    key = item.strip()
    rows = [r for r in sset.supplies if r.supply_id == key] or [
        r for r in sset.supplies if _name(db.supplies, r.supply_id).casefold() == key.casefold()
    ]
    if category is not None:
        cid = _resolve(db.categories, category, "category").id
        rows = [r for r in rows if r.category_id == cid]
    if len(rows) == 1:
        return SetEntryRef(supply_id=rows[0].supply_id, category_id=rows[0].category_id)
    if not rows:
        raise ToolError(f"No '{item}' on standard set '{sset.display_name}'{f' in {category}' if category else ''}.")
    raise ToolError(
        f"'{item}' is on several cards of '{sset.display_name}': "
        + ", ".join(_name(db.categories, r.category_id) for r in rows)
        + ". Pass category."
    )


def _standard_set_view(db: Database, sset: Any, viewer: str | None = None) -> dict[str, Any]:
    viewer_id = _user_id(db, viewer)

    def shown(row: Any) -> bool:
        supply = db.supplies.get(row.supply_id)
        return viewer is None or supply is None or svc.visible_to(supply, viewer_id)

    def row_view(row: Any) -> dict[str, Any]:
        supply = db.supplies.get(row.supply_id)
        return {
            "name": _name(db.supplies, row.supply_id),
            "count": row.count,
            **({"per_person": True} if supply and supply.per_person else {}),
            **({"personal_to": _name(db.users, supply.personal_to)} if supply and supply.personal_to else {}),
        }

    rows = [r for r in sset.supplies if shown(r)]
    return {
        "id": sset.id,
        "name": sset.display_name,
        "description": sset.description,
        "cards": [
            {"category": _name(db.categories, cid), "supplies": [row_view(r) for r in rows if r.category_id == cid]}
            for cid in sset.category_ids
        ],
    }


@mcp.tool(annotations=READ)
@_tool_errors
def get_standard_set(standard_set: str, viewer: str | None = None) -> dict[str, Any]:
    """A standard set laid out like a trip board: its cards (categories) in order, each with its supplies and counts.

    Applying a set to a trip adds every card (even empty ones) and supply. per_person supplies
    become one per trip member. viewer: see it as this person does (name or id): other
    people's personal supplies are left out.
    """
    db = get_db()
    return _standard_set_view(db, _resolve(db.standard_sets, standard_set, "standard set"), viewer)


def _add_to_set(db: Database, set_id: str, items: list[SetItemSpec], categories: list[str], viewer: str | None) -> Any:
    viewer_id = _user_id(db, viewer)
    sset = db.standard_sets.get(set_id)
    for c in categories:
        sset = svc.add_set_category(db, set_id, _category_id(db, c), None)
    for spec in items:
        by_id = spec.name in db.supplies
        body = SetSupplyIn(
            supply_id=spec.name if by_id else None,
            new_name=None if by_id else spec.name,
            category_id=_category_id(db, spec.category) if spec.category else None,
            count=spec.count,
            viewer_id=viewer_id,
        )
        sset = svc.add_set_supply(db, set_id, body)
    return sset


@mcp.tool(annotations=WRITE)
@_tool_errors
def create_standard_set(
    name: str,
    description: str = "",
    items: list[SetItemSpec] | None = None,
    categories: list[str] | None = None,
    viewer: str | None = None,
) -> dict[str, Any]:
    """Create a reusable standard set (e.g. "Car camping basics") to apply to trips later.

    items: supplies with their card and count; unknown supplies and categories are added
    to the library. categories: extra cards to include even while empty. viewer: who is
    asking (name or id), so supply names only match supplies they can see.
    To start from an existing trip, use save_trip_as_standard_set instead.
    """
    db = get_db()
    with db.lock:
        sset = svc.create_standard_set(db, StandardSetIn(display_name=name, description=description))
        sset = _add_to_set(db, sset.id, items or [], categories or [], viewer)
        return _standard_set_view(db, sset, viewer)


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_standard_set(
    standard_set: str,
    name: str | None = None,
    description: str | None = None,
    move_category: str | None = None,
    before_category: str | None = None,
) -> dict[str, Any]:
    """Rename a standard set, change its description, or reorder its cards.

    move_category moves that card in front of before_category (omit it to move the card last).
    """
    db = get_db()
    with db.lock:
        sset = _resolve(db.standard_sets, standard_set, "standard set")
        patch = {k: v for k, v in {"display_name": name, "description": description}.items() if v is not None}
        if patch:
            sset = svc.update_standard_set(db, sset.id, StandardSetPatch(**patch))
        if move_category:
            cid = _resolve(db.categories, move_category, "category").id
            before = _resolve(db.categories, before_category, "category").id if before_category else None
            sset = svc.move_set_category(db, sset.id, cid, before)
        return _standard_set_view(db, sset)


@mcp.tool(annotations=WRITE)
@_tool_errors
def add_to_standard_set(
    standard_set: str,
    items: list[SetItemSpec] | None = None,
    categories: list[str] | None = None,
    viewer: str | None = None,
) -> dict[str, Any]:
    """Add supplies (and optionally empty cards) to a standard set in bulk.

    Unknown supplies and categories are added to the library. A supply appears once per
    card: adding it again raises that row's count by `count` (default: the supply's default count).
    """
    db = get_db()
    with db.lock:
        sset = _resolve(db.standard_sets, standard_set, "standard set")
        return _standard_set_view(db, _add_to_set(db, sset.id, items or [], categories or [], viewer), viewer)


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_standard_set_items(standard_set: str, changes: list[SetItemChange]) -> dict[str, Any]:
    """Change rows of a standard set in bulk: set a count, or move a supply to another card.

    Moving a supply onto a card that already has it merges the two rows (counts add up).
    """
    db = get_db()
    with db.lock:
        sset = _resolve(db.standard_sets, standard_set, "standard set")
        for ch in changes:
            ref = _set_row(db, sset, ch.item, ch.category)
            if ch.count is not None:
                sset = svc.set_set_supply_count(db, sset.id, SetSupplyCountIn(**ref.model_dump(), count=ch.count))
            if ch.move_to is not None:
                cid = _category_id(db, ch.move_to)
                if cid != ref.category_id:
                    sset = svc.move_set_supplies(db, sset.id, SetMoveIn(entries=[ref], category_id=cid))
        return _standard_set_view(db, sset)


@mcp.tool(annotations=REMOVE)
@_tool_errors
def remove_from_standard_set(
    standard_set: str,
    items: list[SetItemRef] | None = None,
    categories: list[str] | None = None,
) -> dict[str, Any]:
    """Take supplies, or whole cards (with every supply on them), off a standard set.

    Library supplies and categories stay; trips the set was applied to are not changed.
    """
    db = get_db()
    with db.lock:
        sset = _resolve(db.standard_sets, standard_set, "standard set")
        refs = [_set_row(db, sset, r.item, r.category) for r in items or []]
        if refs:
            sset = svc.remove_set_supplies(db, sset.id, refs)
        for c in categories or []:
            sset = svc.remove_set_category(db, sset.id, _resolve(db.categories, c, "category").id)
        return _standard_set_view(db, sset)


@mcp.tool(annotations=REMOVE)
@_tool_errors
def delete_standard_set(standard_set: str) -> dict[str, Any]:
    """Delete a standard set from the library. Trips it was applied to keep their items."""
    db = get_db()
    with db.lock:
        sset = _resolve(db.standard_sets, standard_set, "standard set")
        svc.delete_standard_set(db, sset.id)
        return {"deleted": sset.display_name}


@mcp.tool(annotations=REMOVE)
@_tool_errors
def delete_library_entry(kind: Literal["user", "category", "supply"], entries: list[str]) -> dict[str, Any]:
    """Permanently remove users, categories or supplies from the library. Confirm with the person first.

    entries: exact names (any case) or ids; partial names are refused. Nothing is deleted
    unless every entry resolves. Standard sets have their own tool, delete_standard_set.

    supply: deleted if unused; one still on a trip or standard set is archived instead, so
    it leaves the library but stays where it is used (adding it by name restores it).
    category: its supplies, trip items and set rows move to Uncategorized.
    user: removed from every trip, dropping what they bring and their personal supplies.
    """
    db = get_db()
    repo, delete = {
        "user": (db.users, svc.delete_user),
        "category": (db.categories, svc.delete_category),
        "supply": (db.supplies, svc.delete_supply),
    }[kind]
    with db.lock:
        found = {}
        for ref in entries:
            obj = _resolve_exact(repo, ref, kind)
            if kind == "category" and obj.builtin:
                raise svc.Invalid("The built-in Uncategorized category cannot be deleted")
            found[obj.id] = obj
        result: dict[str, Any] = {"deleted": [], "archived": []}
        for obj in found.values():
            outcome = delete(db, obj.id) or {}  # only supplies report archived vs deleted
            result["archived" if outcome.get("archived") else "deleted"].append(obj.display_name)
        return result


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_library_defaults(trip: str, category: str | None = None) -> dict[str, Any]:
    """Set supplies' library default category to the category they sit in on this trip.

    Pass a category to limit it to that card. Supplies on several cards are skipped as ambiguous.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        cid = _resolve(db.categories, category, "category").id if category else None
        result = svc.adopt_trip_categories(db, t.id, cid)
        return {
            "updated": [{"name": s.display_name, "default_category": _name(db.categories, s.default_category_id)} for s in result["updated"]],
            "ambiguous": [s.display_name for s in result["ambiguous"]],
        }


# --- Library write tools -------------------------------------------------------


@mcp.tool(annotations=WRITE)
@_tool_errors
def create_user(name: str, email: str = "") -> dict[str, Any]:
    """Add a person to the library so they can join trips and own items."""
    db = get_db()
    u = svc.create_user(db, name, email)
    return {"id": u.id, "name": u.display_name, "email": u.email}


@mcp.tool(annotations=WRITE)
@_tool_errors
def create_supply(
    name: str,
    default_category: str | None = None,
    default_count: int = 1,
    per_person: bool = False,
    notes: str = "",
    personal_to: str | None = None,
    expires_on: date | None = None,
) -> dict[str, Any]:
    """Add a reusable supply to the library (category created if new). Returns the existing one if the name is taken.

    per_person: trips need one per member (sleeping bag, headlamp) instead of default_count.
    personal_to: make it this person's own supply (name or id): only they see it in the
    library, and adding it to a trip makes it their own item there.
    expires_on: when the current stock goes bad (YYYY-MM-DD), for replenishment.
    """
    db = get_db()
    with db.lock:
        owner_id = _user_id(db, personal_to)
        key = name.strip().casefold()
        same = [s for s in db.supplies.all() if s.display_name.casefold() == key and svc.visible_to(s, owner_id)]
        # A personal supply may share its name with a shared one, but not with the owner's other supplies.
        if existing := next((s for s in same if not owner_id or s.personal_to == owner_id), None):
            return {"id": existing.id, "name": existing.display_name, "already_existed": True, **_supply_owner(db, existing)}
        cid = _category_id(db, default_category) if default_category else UNCATEGORIZED_ID
        s = svc.create_supply(
            db,
            SupplyIn(
                display_name=name,
                default_category_id=cid,
                default_count=default_count,
                per_person=per_person,
                notes=notes,
                personal_to=owner_id,
                expires_on=expires_on,
            ),
        )
        return {
            "id": s.id,
            "name": s.display_name,
            "default_category": _name(db.categories, cid),
            **_supply_owner(db, s),
            **_restock_fields(db, s),
        }


def _supply_owner(db: Database, s: Any) -> dict[str, Any]:
    return {"personal_to": _name(db.users, s.personal_to)} if s.personal_to else {}


def _restock_fields(db: Database, s: Any) -> dict[str, Any]:
    """A supply's replenishment state, only the parts that are set."""
    out: dict[str, Any] = {}
    if s.restock:
        out["restock"] = {
            "flagged_on": s.restock.at.isoformat(),
            **({"by": _name(db.users, s.restock.by)} if s.restock.by else {}),
            **({"note": s.restock.note} if s.restock.note else {}),
        }
    if s.expires_on:
        out["expires_on"] = s.expires_on.isoformat()
    return out


def _restock_reason(s: Any, reason: str) -> str:
    if reason == "low":
        return "running low"
    if reason == "expired":
        return "expired" if s.expires_on <= date.today() else "expires before the trip ends"
    return "expiring soon"


def _restock_label(s: Any, reason: str) -> str:
    if reason == "low":
        return "running low" + (f": {s.restock.note}" if s.restock.note else "")
    if reason == "expired" and s.expires_on <= date.today():
        return f"expired {s.expires_on.isoformat()}"
    return f"expires {s.expires_on.isoformat()}" + (", before the trip ends" if reason == "expired" else "")


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as e:
        raise svc.Invalid(f"'{value}' is not a date; use YYYY-MM-DD") from e


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_supply(
    supply: str,
    name: str | None = None,
    default_category: str | None = None,
    default_count: int | None = None,
    per_person: bool | None = None,
    notes: str | None = None,
    personal_to: str | None = None,
    expires_on: str | None = None,
) -> dict[str, Any]:
    """Change a library supply's name or defaults, or who it belongs to (name or id).

    personal_to: make it this person's own supply, hidden from everyone else's library;
    "" shares it with everyone again. Items already on trips are left as they are.
    expires_on: when the current stock goes bad (YYYY-MM-DD); "" clears it. To record fresh
    stock use mark_restocked, and flag_restock for running low.
    """
    db = get_db()
    with db.lock:
        s = _resolve(db.supplies, supply, "supply")
        patch: dict[str, Any] = {
            k: v
            for k, v in {"display_name": name, "default_count": default_count, "per_person": per_person, "notes": notes}.items()
            if v is not None
        }
        if default_category is not None:
            patch["default_category_id"] = _category_id(db, default_category)
        if personal_to is not None:
            patch["personal_to"] = _user_id(db, personal_to)
        if expires_on is not None:
            patch["expires_on"] = _parse_date(expires_on) if expires_on.strip() else None
        s = svc.update_supply(db, s.id, SupplyPatch(**patch))
        return {
            "id": s.id,
            "name": s.display_name,
            "default_category": _name(db.categories, s.default_category_id),
            "default_count": s.default_count,
            **({"per_person": True} if s.per_person else {}),
            **_supply_owner(db, s),
            **({"notes": s.notes} if s.notes else {}),
            **_restock_fields(db, s),
        }


# --- Replenishment -------------------------------------------------------------


@mcp.tool(annotations=READ)
@_tool_errors
def get_restock_list(trip: str | None = None, viewer: str | None = None, soon_days: int = svc.EXPIRING_SOON_DAYS) -> dict[str, Any]:
    """Library supplies that need restocking.

    due: flagged as running low, or past their expiry date. expiring_soon: expiry date
    within soon_days. With trip, only supplies on that trip, judged by the trip's last day
    (stock that expires mid-trip counts as due). viewer: see it as this person does, without
    other people's personal supplies.
    """
    db = get_db()
    trip_id = _trip(db, trip).id if trip else None
    rows = svc.restock_list(db, _user_id(db, viewer), trip_id, soon_days)

    def view(s: Any, reason: str) -> dict[str, Any]:
        return {
            "id": s.id,
            "name": s.display_name,
            "reason": _restock_reason(s, reason),
            **_supply_owner(db, s),
            **_restock_fields(db, s),
        }

    return {
        "as_of": svc.restock_date(db.trips.get(trip_id) if trip_id else None).isoformat(),
        "due": [view(s, r) for s, r in rows if r != "expiring"],
        "expiring_soon": [view(s, r) for s, r in rows if r == "expiring"],
    }


@mcp.tool(annotations=WRITE)
@_tool_errors
def flag_restock(supplies: list[str], note: str = "", who: str | None = None, flagged: bool = True) -> dict[str, Any]:
    """Flag library supplies (names or ids) as running low / used up, so they get restocked.

    note: e.g. "half a can left". who: the person flagging it. flagged=false takes the flag
    off without restocking (flagged by mistake); use mark_restocked when fresh stock is in.
    """
    db = get_db()
    with db.lock:
        by = _user_id(db, who)
        done = []
        for ref in supplies:
            s = _resolve(db.supplies, ref, "supply")
            s = svc.flag_restock(db, s.id, RestockIn(note=note, by=by)) if flagged else svc.unflag_restock(db, s.id)
            done.append({"name": s.display_name, **_restock_fields(db, s)})
        return {"updated": done}


@mcp.tool(annotations=WRITE)
@_tool_errors
def mark_restocked(supplies: list[str], expires_on: str | None = None) -> dict[str, Any]:
    """Record fresh stock for library supplies (names or ids): clears the running-low flag.

    expires_on: the new stock's expiry date (YYYY-MM-DD), "" to clear it. Left out, an expiry
    date that has passed is cleared and a future one kept.
    """
    db = get_db()
    with db.lock:
        body = RestockedIn() if expires_on is None else RestockedIn(expires_on=_parse_date(expires_on) if expires_on.strip() else None)
        done = []
        for ref in supplies:
            s = svc.mark_restocked(db, _resolve(db.supplies, ref, "supply").id, body)
            done.append({"name": s.display_name, **_restock_fields(db, s)})
        return {"restocked": done}


@mcp.tool(annotations=WRITE)
@_tool_errors
def rename_library_entry(kind: Literal["user", "category", "supply", "standard_set"], entry: str, new_name: str) -> dict[str, Any]:
    """Rename a library entry. Trips reference entries by id, so the new name shows everywhere."""
    db = get_db()
    repo, label, update = {
        "user": (db.users, "user", svc.update_user),
        "category": (db.categories, "category", svc.update_category),
        "supply": (db.supplies, "supply", svc.update_supply),
        "standard_set": (db.standard_sets, "standard set", svc.update_standard_set),
    }[kind]
    with db.lock:
        obj = _resolve(repo, entry, label)

        class Rename(BaseModel):
            display_name: str

        updated = update(db, obj.id, Rename(display_name=new_name))
        return {"id": updated.id, "name": updated.display_name}


# --- Meal tools ------------------------------------------------------------------


class MealSpec(BaseModel):
    name: str = Field(description="Meal name; reuses the library meal (and its ingredients) or creates one")
    day: int = Field(1, ge=1, description="Day of the trip, 1 = first day")
    slot: Literal["breakfast", "lunch", "dinner"] = "dinner"
    owner: str | None = Field(None, description="Who owns the meal (name or id); joins the trip")
    ingredients: list[str] = Field(
        default_factory=list, description='Extra ingredients, "name" or "name, amount" (e.g. "Eggs, 6")'
    )


def _meal(trip: Trip, ref: str) -> TripMeal:
    """Resolve a trip meal by id, or by a name that appears once on the trip."""
    if found := next((m for m in trip.meals if m.id == ref), None):
        return found
    key = ref.strip().casefold()
    matches = [m for m in trip.meals if m.display_name.casefold() == key]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ToolError(f"No meal named '{ref}' on trip '{trip.display_name}'.")
    raise ToolError(
        f"'{ref}' appears {len(matches)} times on this trip; use a meal id: "
        + ", ".join(f"{m.id} (day {m.day + 1} {m.slot.value})" for m in matches)
    )


def _split_ingredient(text: str) -> IngredientIn:
    name, _, amount = text.partition(",")
    return IngredientIn(name=name, amount=amount.strip())


@mcp.tool(annotations=WRITE)
@_tool_errors
def add_meals(trip: str, meals: list[MealSpec]) -> dict[str, Any]:
    """Put meals in a trip's day slots. A library meal brings its ingredients; a new name is
    saved to the library. Extra ingredients are added to the trip meal and its library meal."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        for spec in meals:
            library = svc._find_by_name(db.meals, spec.name)
            body = TripMealIn(
                day=spec.day - 1,
                slot=MealSlot(spec.slot),
                meal_id=library.id if library else None,
                new_name=None if library else spec.name,
                owner_id=_user_id(db, spec.owner),
            )
            t = svc.add_trip_meal(db, t.id, body)
            meal = t.meals[-1]
            for text in spec.ingredients:
                t = svc.add_ingredient(db, t.id, meal.id, _split_ingredient(text))
        return get_meals(t.id)


@mcp.tool(annotations=WRITE)
@_tool_errors
def check_ingredients(trip: str, meal: str, ingredients: list[str] | None = None, checked: bool = True) -> dict[str, Any]:
    """Check off (or uncheck) a meal's ingredients by name or id; omit ingredients for all of them."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        m = _meal(t, meal)
        if ingredients is None:
            t = svc.set_meal_checked(db, t.id, m.id, checked)
        else:
            for ref in ingredients:
                key = ref.strip().casefold()
                x = next((x for x in m.ingredients if x.id == ref or x.name.casefold() == key), None)
                if x is None:
                    raise ToolError(f"'{m.display_name}' has no ingredient '{ref}'.")
                t = svc.update_ingredient(db, t.id, m.id, x.id, IngredientPatch(checked=checked))
        return _meal_view(db, t, _meal(t, m.id))


# --- Trip notes ------------------------------------------------------------------


def _note(trip: Trip, ref: str) -> TripNote:
    """Resolve a note by id, or by a piece of its text that only one note contains."""
    if note := next((n for n in trip.notes if n.id == ref.strip()), None):
        return note
    key = ref.strip().casefold()
    matches = [n for n in trip.notes if key and key in n.text.casefold()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ToolError(f"No note on '{trip.display_name}' has id or text '{ref}'. get_trip_notes lists them.")
    raise ToolError(f"'{ref}' is in {len(matches)} notes on '{trip.display_name}'; use a note id from get_trip_notes.")


def _notes_view(db: Database, trip: Trip) -> dict[str, Any]:
    return {"trip": trip.display_name, "notes": [_note_view(db, n) for n in svc.sorted_notes(trip)]}


@mcp.tool(annotations=READ)
@_tool_errors
def get_trip_notes(trip: str) -> dict[str, Any]:
    """A trip's shared notes (pinned first, then newest first): text, who wrote it, when, and edits."""
    db = get_db()
    return _notes_view(db, _trip(db, trip))


@mcp.tool(annotations=WRITE)
@_tool_errors
def add_trip_note(trip: str, text: str, who: str | None = None, pinned: bool = False) -> dict[str, Any]:
    """Add a free-form note to a trip, e.g. "Gate code 4512" or "Bob drives; leave 7am".

    who: the person writing it (name or id), shown as its author. pinned keeps it at the top.
    Returns the trip's notes.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        t = svc.add_note(db, t.id, NoteIn(text=text, pinned=pinned, by=_user_id(db, who)))
        return _notes_view(db, t)


@mcp.tool(annotations=WRITE)
@_tool_errors
def update_trip_note(
    trip: str, note: str, text: str | None = None, pinned: bool | None = None, who: str | None = None
) -> dict[str, Any]:
    """Change a trip note: replace its text and/or pin (pinned=true) or unpin it.

    note: the note's id, or a piece of text only that note contains.
    who: the person making the edit (name or id). To add a line, pass the full new text.
    """
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        n = _note(t, note)
        t = svc.update_note(db, t.id, n.id, NotePatch(text=text, pinned=pinned, by=_user_id(db, who)))
        return _notes_view(db, t)


@mcp.tool(annotations=REMOVE)
@_tool_errors
def remove_trip_note(trip: str, note: str) -> dict[str, Any]:
    """Delete a trip note (by id, or a piece of text only that note contains). Returns the remaining notes."""
    db = get_db()
    with db.lock:
        t = _trip(db, trip)
        t = svc.remove_note(db, t.id, _note(t, note).id)
        return _notes_view(db, t)


# --- Resource and prompt -------------------------------------------------------


@mcp.resource("trip://{trip_id}", name="trip", description="A trip as a Markdown packing list", mime_type="text/markdown")
def trip_resource(trip_id: str) -> str:
    db = get_db()
    return trip_markdown(db, _trip(db, trip_id))


@mcp.prompt(description="Plan or top up a trip's supplies using the shared library")
def plan_trip(trip: str, notes: str = "") -> str:
    extra = f"\nExtra context from the user: {notes}" if notes else ""
    return f"""Help plan supplies for the trip "{trip}".{extra}

1. Call get_trip and trip_gaps to see what is already there.
2. Call search_library for standard_sets and supplies; prefer reusing existing entries and sets.
3. Propose additions grouped by category with counts, and ask before making large changes.
4. Apply agreed changes with add_items / update_items in bulk (one call per batch, not per item).
5. Use per_person for things everyone brings their own of, and split shared items between people with update_items.
6. Finish with trip_gaps and summarise what is still short, to buy or unassigned,
   including meal ingredients not checked off yet (get_meals with only_missing for detail)."""


# --- HTTP mounting -------------------------------------------------------------


class MCPEndpoint:
    """ASGI endpoint for /mcp with optional bearer-token auth (MCP_TOKEN env var).

    The SDK's session manager can only run once, so each app lifespan builds a
    fresh streamable-HTTP app via `start()` and this endpoint forwards to it.
    """

    def __init__(self) -> None:
        self._app: Starlette | None = None

    def build(self) -> Starlette:
        # host="0.0.0.0" disables the SDK's localhost-only Host check so LAN clients
        # can connect; the REST API is equally reachable, and MCP_TOKEN guards writes.
        self._app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")
        return self._app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = os.environ.get("MCP_TOKEN", "")
        if token and scope["type"] == "http":
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            if not hmac.compare_digest(auth, f"Bearer {token}"):
                await JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
        if self._app is None:
            await JSONResponse({"error": "MCP server not started"}, status_code=503)(scope, receive, send)
            return
        await self._app(scope, receive, send)


endpoint = MCPEndpoint()
