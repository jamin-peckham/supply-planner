import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app.mcp_server import mcp


def call(tool, /, **args):
    result = asyncio.run(mcp.call_tool(tool, args))
    if result.structured_content is not None:
        data = result.structured_content
        # Non-object return types are wrapped as {"result": ...}
        return data["result"] if set(data) == {"result"} else data
    return json.loads(result.content[0].text)


@pytest.fixture
def seeded(client):
    call("create_user", name="Alice Smith", email="alice@example.com")
    call("create_user", name="Bob")
    trip = call("create_trip", name="Lake", members=["Alice Smith"])
    return trip


def test_create_trip_and_add_items_by_name(seeded):
    trip = call(
        "add_items",
        trip="Lake",
        items=[
            {"name": "Stove", "category": "Cooking", "count": 2, "owner": "Bob"},
            {"name": "Tent", "category": "Shelter", "status": "owned"},
            {"name": "Stove", "category": "Cooking", "owner": "alice smith"},
        ],
    )
    cats = {c["category"]: c["items"] for c in trip["categories"]}
    assert set(cats) == {"Cooking", "Shelter"}
    [stove] = cats["Cooking"]  # the second Stove became Alice's claim on the same item
    assert (stove["target"], stove["covered"]) == (3, 3)
    assert [(b["who"], b["count"]) for b in stove["bringing"]] == [("Bob", 2), ("Alice Smith", 1)]
    assert cats["Shelter"][0]["bringing"] == [] and cats["Shelter"][0]["short"] == 1
    assert set(trip["members"]) == {"Alice Smith", "Bob"}  # owners join
    # library remembers new supplies/categories
    assert [s["name"] for s in call("search_library", kind="supplies")] == ["Stove", "Tent"]


def _find(trip, name):
    return next(i for c in trip["categories"] for i in c["items"] if i["name"] == name)


def test_update_items_splits_and_ambiguity(seeded):
    call("add_items", trip="Lake", items=[{"name": "Water", "count": 6}, {"name": "Stove"}, {"name": "Stove", "category": "Cooking"}])
    trip = call("update_items", trip="Lake", changes=[{"item": "Water", "bringing": [{"who": "Alice Smith", "count": 4}, {"who": "Bob"}]}])
    water = _find(trip, "Water")
    assert [(b["who"], b["count"]) for b in water["bringing"]] == [("Alice Smith", 4), ("Bob", 2)]
    assert water["short"] == 0 and not water["packed"]

    trip = call("update_items", trip="Lake", changes=[{"item": "Water", "packed": True}])
    water = _find(trip, "Water")
    assert water["packed"] and all(b["status"] == "owned" for b in water["bringing"])

    trip = call("update_items", trip="Lake", changes=[{"item": "Water", "bringing": [{"who": "Bob", "count": 0}]}])
    assert _find(trip, "Water")["short"] == 2

    with pytest.raises(ToolError, match="appears 2 times"):
        call("update_items", trip="Lake", changes=[{"item": "Stove", "packed": True}])


def test_per_person_items(seeded):
    call("create_supply", name="Sleeping bag", per_person=True)
    trip = call("add_items", trip="Lake", items=[{"name": "Sleeping bag"}])
    bag = _find(trip, "Sleeping bag")
    assert bag["per_person"] and bag["target"] == 1  # one member so far
    trip = call("update_trip", trip="Lake", add_members=["Bob"])
    assert _find(trip, "Sleeping bag")["target"] == 2
    call("update_items", trip="Lake", changes=[{"item": "Sleeping bag", "bringing": [{"who": "Bob"}]}])
    gaps = call("trip_gaps", trip="Lake")
    assert gaps["short"] == [{"name": "Sleeping bag", "category": "Uncategorized", "missing": 1, "missing_people": ["Alice Smith"]}]


def test_errors_are_readable(seeded):
    with pytest.raises(ToolError, match="No trip matches 'Nowhere'"):
        call("get_trip", trip="Nowhere")
    with pytest.raises(ToolError, match="No user matches"):
        call("add_items", trip="Lake", items=[{"name": "Rope", "owner": "Zed"}])


def test_gaps_sets_and_templates(seeded):
    call("add_items", trip="Lake", items=[{"name": "Rope", "owner": "Bob"}, {"name": "Map", "owner": "Alice Smith", "status": "owned"}, {"name": "Tarp"}])
    call("add_categories", trip="Lake", categories=["First Aid"])
    gaps = call("trip_gaps", trip="Lake")
    assert gaps["to_buy"] == ["Rope (Bob)"]
    assert [i["name"] for i in gaps["short"]] == ["Tarp"]
    assert gaps["empty_categories"] == ["First Aid"]
    assert gaps["bringing_by_person"] == {"Alice Smith": ["Map (owned)"], "Bob": ["Rope (needed)"]}

    call("save_trip_as_standard_set", trip="Lake", name="Basics")
    new = call("create_trip", name="River", template_trip="Lake", start_date="2027-06-01")
    assert new["start_date"] == "2027-06-01"
    assert new["totals"]["items"] == 3 and new["totals"]["short"] == 3

    empty = call("create_trip", name="Beach", standard_sets=["Basics"])
    assert empty["totals"]["items"] == 3


def test_remove_and_rename(seeded):
    call("add_items", trip="Lake", items=[{"name": "Rope", "category": "Gear"}])
    call("rename_library_entry", kind="category", entry="Gear", new_name="Equipment")
    trip = call("get_trip", trip="Lake")
    assert [c["category"] for c in trip["categories"]] == ["Equipment"]
    trip = call("remove_items", trip="Lake", items=["Rope"])
    assert trip["totals"]["items"] == 0
    trip = call("remove_category_from_trip", trip="Lake", category="Equipment")
    assert trip["categories"] == []


def test_update_category_items(seeded):
    call("add_items", trip="Lake", items=[{"name": "Tent", "category": "Shelter", "owner": "Alice Smith"}, {"name": "Tarp", "category": "Shelter"}])
    trip = call("update_category_items", trip="Lake", category="Shelter", status="owned")
    tent, tarp = trip["categories"][0]["items"]
    assert tent["bringing"][0]["status"] == "owned" and tarp["bringing"] == []
    trip = call("update_category_items", trip="Lake", category="Shelter", packed=True)
    assert trip["categories"][0]["items"][0]["bringing"][0]["packed"] is True
    with pytest.raises(ToolError, match="Give status"):
        call("update_category_items", trip="Lake", category="Shelter")
    call("create_trip", name="Beach")
    with pytest.raises(ToolError, match="not on this trip"):
        call("update_category_items", trip="Beach", category="Shelter", status="owned")


def test_trip_resource_markdown(seeded):
    from app.mcp_server import trip_markdown
    from app.storage import get_db

    call("add_items", trip="Lake", items=[{"name": "Tent", "category": "Shelter", "count": 2}, {"name": "Stove", "owner": "Bob"}])
    db = get_db()
    md = trip_markdown(db, db.trips.all()[0])
    assert "# Lake" in md and "## Shelter" in md and "- [ ] Tent 0/2 — unclaimed" in md
    assert "- [ ] Stove 1/1 — Bob (needed)" in md


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def test_http_endpoint_and_token(client, monkeypatch):
    r = client.post("/mcp", json=INIT, headers={**HEADERS, "Host": "192.168.1.10:8085"})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "supply-planner"

    monkeypatch.setenv("MCP_TOKEN", "s3cret")
    assert client.post("/mcp", json=INIT, headers=HEADERS).status_code == 401
    r = client.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    # REST API stays open (token only guards MCP)
    assert client.get("/api/trips").status_code == 200


def test_move_items_and_categories(seeded):
    call("add_items", trip="Lake", items=[{"name": "Stove", "category": "Cooking"}, {"name": "Pot", "category": "Cooking"}, {"name": "Tent", "category": "Shelter"}])
    trip = call("move_items", trip="Lake", items=["Pot"], before="Stove")
    assert [i["name"] for i in trip["categories"][0]["items"]] == ["Pot", "Stove"]
    trip = call("move_items", trip="Lake", items=["Stove"], category="Shelter")
    cats = {c["category"]: [i["name"] for i in c["items"]] for c in trip["categories"]}
    assert cats == {"Cooking": ["Pot"], "Shelter": ["Tent", "Stove"]}
    trip = call("move_category", trip="Lake", category="Shelter", before="Cooking")
    assert [c["category"] for c in trip["categories"]] == ["Shelter", "Cooking"]


def test_update_library_defaults(seeded):
    call("create_supply", name="Stove", default_category="Cooking")
    call("create_supply", name="Rope", default_category="Misc")
    call("add_items", trip="Lake", items=[
        {"name": "Stove", "category": "Kitchen"},
        {"name": "Rope", "category": "Kitchen"},
        {"name": "Rope", "category": "Shelter"},
    ])
    result = call("update_library_defaults", trip="Lake")
    assert result == {"updated": [{"name": "Stove", "default_category": "Kitchen"}], "ambiguous": ["Rope"]}
    result = call("update_library_defaults", trip="Lake", category="Shelter")
    assert result["updated"] == [{"name": "Rope", "default_category": "Shelter"}]


def test_meals_and_missing_ingredients(seeded, client):
    client.post("/api/meals", json={"display_name": "Pancakes", "ingredients": [{"name": "Flour", "amount": "2 cups"}, {"name": "Eggs", "amount": "6"}]})
    client.patch(f"/api/trips/{seeded['id']}", json={"start_date": "2026-12-18", "end_date": "2026-12-20"})
    plan = call(
        "add_meals",
        trip="Lake",
        meals=[
            {"name": "Pancakes", "day": 2, "slot": "breakfast", "owner": "Bob"},
            {"name": "Chili", "day": 1, "ingredients": ["Beef, 2 lb", "Onion"]},
        ],
    )
    chili, pancakes = plan["meals"]  # day order
    assert (chili["name"], chili["day"], chili["date"], chili["slot"], chili["owner"]) == ("Chili", 1, "2026-12-18", "dinner", None)
    assert [(x["name"], x.get("amount")) for x in chili["ingredients"]] == [("Beef", "2 lb"), ("Onion", None)]
    assert (pancakes["date"], pancakes["owner"], pancakes["missing"]) == ("2026-12-19", "Bob", 2)
    # New meal names are saved to the library, with their ingredients.
    lib = {m["name"]: m for m in call("search_library", kind="meals")}
    assert [x["name"] for x in lib["Chili"]["ingredients"]] == ["Beef", "Onion"]

    meal = call("check_ingredients", trip="Lake", meal="Chili", ingredients=["onion"])
    assert [x["checked"] for x in meal["ingredients"]] == [False, True]
    call("check_ingredients", trip="Lake", meal="Pancakes", ingredients=["Eggs"])

    missing = call("get_meals", trip="Lake", only_missing=True)
    assert [(x["ingredient"], x["meal"], x["owner"]) for x in missing["missing_ingredients"]] == [
        ("Beef", "Chili", None),
        ("Flour", "Pancakes", "Bob"),
    ]
    assert [[x["name"] for x in m["ingredients"]] for m in missing["meals"]] == [["Beef"], ["Flour"]]
    bobs = call("get_meals", trip="Lake", owner="Bob")
    assert [m["name"] for m in bobs["meals"]] == ["Pancakes"] and len(bobs["missing_ingredients"]) == 1

    gaps = call("trip_gaps", trip="Lake")
    assert gaps["missing_ingredients"] == ["Beef (2 lb) — Chili, day 1 dinner", "Flour (2 cups) — Pancakes, day 2 breakfast (Bob)"]
    assert gaps["meals_without_owner"] == ["Chili (day 1 dinner)"]
    [trip] = call("list_trips")
    assert (trip["totals"]["meals"], trip["totals"]["missing_ingredients"]) == (2, 2) and "meals" not in trip

    call("check_ingredients", trip="Lake", meal="Chili")  # all of them
    assert call("get_meals", trip="Lake", only_missing=True)["meals"][0]["name"] == "Pancakes"
    with pytest.raises(ToolError, match="no ingredient"):
        call("check_ingredients", trip="Lake", meal="Chili", ingredients=["Saffron"])
    with pytest.raises(ToolError, match="No meal named"):
        call("check_ingredients", trip="Lake", meal="Soup")
    md = asyncio.run(mcp.read_resource(f"trip://{seeded['id']}"))
    text = md[0].content if hasattr(md[0], "content") else md[0].text
    assert "Day 2 (2026-12-19) breakfast: Pancakes — Bob" in text and "- [ ] Flour (2 cups)" in text


def test_forgotten_tools(seeded):
    call("create_trip", name="Beach")
    call("log_forgotten", trip="Lake", items=["Sunscreen", "Bug spray"], who="Bob")
    log = call("get_forgotten", trip="Lake")
    assert [(x["name"], x["by"]) for x in log["logged"]] == [("Sunscreen", "Bob"), ("Bug spray", "Bob")]
    beach = call("get_forgotten", trip="Beach")
    assert beach["logged"] == [] and [r["name"] for r in beach["reminders"]] == ["Bug spray", "Sunscreen"]
    assert beach["reminders"][0]["forgotten_on"] == ["Lake"]
    beach = call("skip_reminders", trip="Beach", items=["Bug spray"])
    assert [r["name"] for r in beach["reminders"]] == ["Sunscreen"] and beach["skipped"] == ["Bug spray"]
    assert call("trip_gaps", trip="Beach")["forgotten_before"] == ["Sunscreen"]
    beach = call("skip_reminders", trip="Beach", items=["bug spray"], skipped=False)
    assert beach["skipped"] == [] and len(beach["reminders"]) == 2
    log = call("unlog_forgotten", trip="Lake", items=["sunscreen", log["logged"][1]["id"]])
    assert log["logged"] == []
    with pytest.raises(ToolError, match="isn't logged"):
        call("unlog_forgotten", trip="Lake", items=["Tent"])


def test_viewer_hides_other_peoples_personal_items(seeded):
    call(
        "add_items",
        trip="Lake",
        items=[
            {"name": "Tent", "category": "Shelter"},
            {"name": "Book", "category": "Shelter", "owner": "Bob", "personal": True},
        ],
    )
    names = lambda view: [i["name"] for c in view["categories"] for i in c["items"]]  # noqa: E731
    assert names(call("get_trip", trip="Lake")) == ["Tent", "Book"]
    assert names(call("get_trip", trip="Lake", viewer="Bob")) == ["Tent", "Book"]
    alice = call("get_trip", trip="Lake", viewer="Alice Smith")
    assert names(alice) == ["Tent"] and alice["totals"]["items"] == 1
    assert [s["name"] for s in call("trip_gaps", trip="Lake", viewer="Alice Smith")["short"]] == ["Tent"]
    assert "Book (needed)" in call("trip_gaps", trip="Lake")["bringing_by_person"]["Bob"]


def test_undo_removal_tools(seeded):
    call("add_items", trip="Lake", items=[{"name": "Rope", "category": "Gear"}, {"name": "Tarp", "category": "Gear"}, {"name": "Stove", "category": "Cooking"}])
    trip = call("remove_items", trip="Lake", items=["Rope", "Tarp"])
    assert trip["totals"]["items"] == 1 and trip["removal_id"]
    trip = call("remove_category_from_trip", trip="Lake", category="Cooking")
    assert trip["categories"] == [{"category": "Gear", "items": []}]
    removed = call("recently_removed", trip="Lake")
    assert removed[0]["categories"] == ["Cooking"] and removed[0]["items"] == [{"name": "Stove", "category": "Cooking"}]
    assert [i["name"] for i in removed[1]["items"]] == ["Rope", "Tarp"]
    # default: the latest removal
    trip = call("undo_removal", trip="Lake")
    assert [c["category"] for c in trip["categories"]] == ["Gear", "Cooking"]
    trip = call("undo_removal", trip="Lake", removal=removed[1]["id"])
    assert [c["category"] for c in trip["categories"]] == ["Gear", "Cooking"]
    assert [i["name"] for i in trip["categories"][0]["items"]] == ["Rope", "Tarp"]
    assert call("recently_removed", trip="Lake") == []
    with pytest.raises(ToolError, match="Nothing to undo"):
        call("undo_removal", trip="Lake")


def test_trip_notes_tools(seeded):
    out = call("add_trip_note", trip="Lake", text="Gate code 4512", who="Alice Smith")
    out = call("add_trip_note", trip="Lake", text="Bob drives, leave 7am", who="Bob")
    assert [n["text"] for n in out["notes"]] == ["Bob drives, leave 7am", "Gate code 4512"]
    assert out["notes"][1]["by"] == "Alice Smith" and "updated_at" not in out["notes"][1]

    # Refer to a note by a piece of its text; pinning moves it to the top
    out = call("update_trip_note", trip="Lake", note="gate code", pinned=True, text="Gate code 4512#", who="Bob")
    top = out["notes"][0]
    assert (top["text"], top["pinned"], top["updated_by"]) == ("Gate code 4512#", True, "Bob")
    assert call("get_trip_notes", trip="Lake") == out

    trip = call("get_trip", trip="Lake")
    assert [n["text"] for n in trip["notes"]] == ["Gate code 4512#", "Bob drives, leave 7am"]
    [listed] = call("list_trips")
    assert listed["note_count"] == 2 and "notes" not in listed

    with pytest.raises(ToolError, match="2 notes"):
        call("remove_trip_note", trip="Lake", note="e")
    with pytest.raises(ToolError, match="No note"):
        call("remove_trip_note", trip="Lake", note="tent")
    with pytest.raises(ToolError, match="empty"):
        call("update_trip_note", trip="Lake", note="Bob drives", text="  ")

    out = call("remove_trip_note", trip="Lake", note=top["id"])
    assert [n["text"] for n in out["notes"]] == ["Bob drives, leave 7am"]


def test_trip_notes_in_markdown_resource(seeded):
    from app.mcp_server import trip_resource

    call("add_trip_note", trip="Lake", text="Campsite 12\nCheck-in 3pm", who="Bob", pinned=True)
    md = trip_resource(seeded["id"])
    assert "## Notes\n- 📌 Bob: Campsite 12\n  Check-in 3pm" in md


def test_search_library_marks_and_skips_supplies_in_trip(seeded):
    call("create_supply", name="Lantern")
    call("add_items", trip="Lake", items=[{"name": "Stove", "category": "Cooking"}])
    marked = {s["name"]: s.get("in_trip", False) for s in call("search_library", kind="supplies", trip="Lake")}
    assert marked == {"Lantern": False, "Stove": True}
    assert [s["name"] for s in call("search_library", kind="supplies", trip="Lake", exclude_in_trip=True)] == ["Lantern"]
    # without a trip nothing is marked
    assert all("in_trip" not in s for s in call("search_library", kind="supplies"))
    with pytest.raises(ToolError, match="needs a trip"):
        call("search_library", kind="supplies", exclude_in_trip=True)


def test_personal_library_supplies(seeded):
    made = call("create_supply", name="Retainer", default_category="Toiletries", personal_to="Bob")
    assert made["personal_to"] == "Bob"
    # Alice making her own "Retainer" gets a separate supply, not Bob's
    hers = call("create_supply", name="Retainer", personal_to="Alice Smith")
    assert hers["id"] != made["id"] and not hers.get("already_existed")
    assert call("create_supply", name="retainer", personal_to="Bob")["already_existed"] is True

    names = lambda **kw: [(s["name"], s.get("personal_to")) for s in call("search_library", kind="supplies", **kw)]
    assert names(viewer="Bob") == [("Retainer", "Bob")]
    assert names(viewer="Alice Smith") == [("Retainer", "Alice Smith")]
    assert len(names()) == 2

    # Adding Bob's supply by id makes it his own item, with no owner given
    trip = call("add_items", trip="Lake", items=[{"name": made["id"]}])
    [item] = trip["categories"][0]["items"]
    assert item["personal_to"] == "Bob" and item["bringing"][0]["who"] == "Bob"
    with pytest.raises(ToolError, match="only they can bring it"):
        call("add_items", trip="Lake", items=[{"name": made["id"], "owner": "Alice Smith"}])


def test_update_supply_shares_and_hides(seeded):
    call("create_supply", name="Book")
    s = call("update_supply", supply="Book", personal_to="Bob", default_count=2, default_category="Fun")
    assert (s["personal_to"], s["default_count"], s["default_category"]) == ("Bob", 2, "Fun")
    assert call("search_library", kind="supplies", viewer="Alice Smith") == []
    s = call("update_supply", supply="Book", personal_to="")
    assert "personal_to" not in s
    assert [x["name"] for x in call("search_library", kind="supplies", viewer="Alice Smith")] == ["Book"]


def test_forgotten_personal_supply_reminders_follow_viewer(seeded):
    call("create_supply", name="Night guard", personal_to="Bob")
    call("log_forgotten", trip="Lake", items=["Night guard"], who="Bob")
    call("create_trip", name="Beach", members=["Alice Smith", "Bob"])
    assert call("trip_gaps", trip="Beach", viewer="Bob")["forgotten_before"] == ["Night guard"]
    assert call("trip_gaps", trip="Beach", viewer="Alice Smith")["forgotten_before"] == []
    assert call("get_forgotten", trip="Beach", viewer="Alice Smith")["reminders"] == []


def test_search_library_in_trip_follows_viewer(seeded):
    call("create_supply", name="Retainer", personal_to="Bob")
    call("create_supply", name="Lantern")
    call("add_items", trip="Lake", items=[{"name": "Retainer", "owner": "Bob"}])
    for_bob = call("search_library", kind="supplies", trip="Lake", exclude_in_trip=True, viewer="Bob")
    assert [s["name"] for s in for_bob] == ["Lantern"]
    for_alice = call("search_library", kind="supplies", trip="Lake", viewer="Alice Smith")
    assert [(s["name"], s.get("in_trip", False)) for s in for_alice] == [("Lantern", False)]


def test_restock_tools(seeded):
    from datetime import date, timedelta

    soon = (date.today() + timedelta(days=10)).isoformat()
    call("create_supply", name="Propane")
    call("create_supply", name="Sunscreen", expires_on=soon)
    flagged = call("flag_restock", supplies=["propane"], note="one can left", who="Bob")
    assert flagged["updated"][0]["restock"]["by"] == "Bob"
    assert flagged["updated"][0]["restock"]["note"] == "one can left"

    listed = call("get_restock_list")
    assert [(x["name"], x["reason"]) for x in listed["due"]] == [("Propane", "running low")]
    assert [(x["name"], x["expires_on"]) for x in listed["expiring_soon"]] == [("Sunscreen", soon)]
    assert next(s for s in call("search_library", kind="supplies") if s["name"] == "Propane")["restock"]["note"] == "one can left"

    # On a trip, stock expiring before the trip ends is due, and trip_gaps says so
    end = (date.today() + timedelta(days=12)).isoformat()
    call("update_trip", trip="Lake", end_date=end)
    call("add_items", trip="Lake", items=[{"name": "Sunscreen"}, {"name": "Propane"}])
    due = call("get_restock_list", trip="Lake")["due"]
    assert {(x["name"], x["reason"]) for x in due} == {("Propane", "running low"), ("Sunscreen", "expires before the trip ends")}
    gaps = call("trip_gaps", trip="Lake")["needs_restock"]
    assert "Propane (running low: one can left)" in gaps and f"Sunscreen (expires {soon}, before the trip ends)" in gaps

    later = (date.today() + timedelta(days=365)).isoformat()
    done = call("mark_restocked", supplies=["Propane", "Sunscreen"], expires_on=later)
    assert done["restocked"] == [{"name": "Propane", "expires_on": later}, {"name": "Sunscreen", "expires_on": later}]
    assert call("get_restock_list") == {"as_of": date.today().isoformat(), "due": [], "expiring_soon": []}

    call("flag_restock", supplies=["Propane"])
    assert "restock" not in call("flag_restock", supplies=["Propane"], flagged=False)["updated"][0]
    cleared = call("update_supply", supply="Sunscreen", expires_on="")
    assert "expires_on" not in cleared
    with pytest.raises(ToolError, match="not a date"):
        call("update_supply", supply="Sunscreen", expires_on="soon")


def test_restock_list_viewer_hides_personal(seeded):
    call("create_supply", name="Contacts", personal_to="Alice Smith")
    call("flag_restock", supplies=["Contacts"], who="Alice Smith")
    assert [x["name"] for x in call("get_restock_list", viewer="Alice Smith")["due"]] == ["Contacts"]
    assert call("get_restock_list", viewer="Bob")["due"] == []


def test_standard_set_tools(seeded):
    s = call(
        "create_standard_set",
        name="Car camping",
        description="The usual",
        items=[{"name": "Stove", "category": "Cooking", "count": 2}, {"name": "Tent", "category": "Shelter"}],
        categories=["First aid"],
    )
    assert [c["category"] for c in s["cards"]] == ["First aid", "Cooking", "Shelter"]
    assert s["cards"][1]["supplies"] == [{"name": "Stove", "count": 2}]

    s = call("add_to_standard_set", standard_set="car camping", items=[{"name": "Stove", "category": "Cooking"}, {"name": "Lantern"}])
    cards = {c["category"]: c["supplies"] for c in s["cards"]}
    assert cards["Cooking"] == [{"name": "Stove", "count": 3}]  # re-adding raised the count
    assert cards["Uncategorized"] == [{"name": "Lantern", "count": 1}]

    s = call(
        "update_standard_set_items",
        standard_set="Car camping",
        changes=[{"item": "Lantern", "move_to": "Shelter", "count": 2}, {"item": "stove", "count": 1}],
    )
    cards = {c["category"]: c["supplies"] for c in s["cards"]}
    assert cards["Shelter"] == [{"name": "Tent", "count": 1}, {"name": "Lantern", "count": 2}]
    assert cards["Cooking"] == [{"name": "Stove", "count": 1}]

    s = call("update_standard_set", standard_set="Car camping", name="Camping", move_category="First aid")
    assert s["name"] == "Camping" and s["cards"][-1]["category"] == "First aid"

    s = call("remove_from_standard_set", standard_set="Camping", items=[{"item": "Tent"}], categories=["First aid"])
    assert [c["category"] for c in s["cards"]] == ["Cooking", "Shelter", "Uncategorized"]
    assert call("get_standard_set", standard_set="Camping") == s

    with pytest.raises(ToolError, match="No 'Tent'"):
        call("remove_from_standard_set", standard_set="Camping", items=[{"item": "Tent"}])

    trip = call("apply_standard_set", trip="Lake", standard_set="Camping")
    assert {c["category"] for c in trip["categories"]} >= {"Cooking", "Shelter"}

    assert call("delete_standard_set", standard_set="Camping") == {"deleted": "Camping"}
    assert call("search_library", kind="standard_sets") == []


def test_standard_set_rows_on_several_cards_need_a_category(seeded):
    call("create_standard_set", name="Kit", items=[{"name": "Rope", "category": "Camp"}, {"name": "Rope", "category": "Boat"}])
    with pytest.raises(ToolError, match="several cards"):
        call("update_standard_set_items", standard_set="Kit", changes=[{"item": "Rope", "count": 3}])
    s = call("update_standard_set_items", standard_set="Kit", changes=[{"item": "Rope", "category": "Boat", "count": 3}])
    assert {c["category"]: c["supplies"] for c in s["cards"]}["Boat"] == [{"name": "Rope", "count": 3}]


def test_get_standard_set_hides_other_peoples_personal_supplies(seeded):
    call("create_supply", name="Pillow", personal_to="Bob")
    call("create_standard_set", name="Sleep", items=[{"name": "Pillow", "category": "Bed"}], viewer="Bob")
    everyone = call("get_standard_set", standard_set="Sleep")
    assert everyone["cards"][0]["supplies"] == [{"name": "Pillow", "count": 1, "personal_to": "Bob"}]
    assert call("get_standard_set", standard_set="Sleep", viewer="Bob") == everyone
    assert call("get_standard_set", standard_set="Sleep", viewer="Alice Smith")["cards"][0]["supplies"] == []


def test_delete_library_entries(seeded):
    call("add_items", trip="Lake", items=[{"name": "Ladle", "category": "Kitchen"}])
    call("create_supply", name="Plastic ladle")
    call("create_supply", name="Soup pot", category="Kitchen")

    # partial names are refused, and one bad entry deletes nothing
    with pytest.raises(ToolError, match="No supply is named"):
        call("delete_library_entry", kind="supply", entries=["Plastic ladle", "Soup"])
    assert len(call("search_library", kind="supplies")) == 3

    # unused is deleted, in-use is archived and stays on the trip
    result = call("delete_library_entry", kind="supply", entries=["plastic ladle", "Ladle"])
    assert result == {"deleted": ["Plastic ladle"], "archived": ["Ladle"]}
    assert [s["name"] for s in call("search_library", kind="supplies")] == ["Soup pot"]
    assert _find(call("get_trip", trip="Lake"), "Ladle")

    call("delete_library_entry", kind="category", entries=["Kitchen"])
    assert call("search_library", kind="supplies")[0]["default_category"] == "Uncategorized"
    with pytest.raises(ToolError, match="built-in"):
        call("delete_library_entry", kind="category", entries=["Uncategorized"])

    call("delete_library_entry", kind="user", entries=["Bob"])
    assert [u["name"] for u in call("search_library", kind="users")] == ["Alice Smith"]
