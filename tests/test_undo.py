from app.models import UNCATEGORIZED_ID

"""Undoing removals: items, category cards and meals go back where they were."""


def _setup(client, make):
    a = make.user("A")
    cook, shelter = make.category("Cooking"), make.category("Shelter")
    t = make.trip()
    add = lambda name, cat, **kw: client.post(f"/api/trips/{t['id']}/items", json={"new_name": name, "category_id": cat["id"], **kw}).json()
    for name in ("Stove", "Pot", "Spoon"):
        add(name, cook)
    trip = add("Tent", shelter, owner_id=a["id"], count=2)
    return t, a, cook, shelter, trip


def _names(client, trip):
    supplies = {s["id"]: s["display_name"] for s in client.get("/api/supplies").json()}
    return [supplies[i["supply_id"]] for i in trip["items"]]


def test_undo_item_removal_restores_position_and_claims(client, make):
    t, a, cook, shelter, trip = _setup(client, make)
    pot = trip["items"][1]
    trip = client.delete(f"/api/trips/{t['id']}/items/{pot['id']}").json()
    assert _names(client, trip) == ["Stove", "Spoon", "Tent"]
    [removal] = trip["removed"]
    assert [i["id"] for i in removal["items"]] == [pot["id"]]
    trip = client.post(f"/api/trips/{t['id']}/removed/{removal['id']}/restore").json()
    assert _names(client, trip) == ["Stove", "Pot", "Spoon", "Tent"]
    assert trip["items"][1] == pot and trip["removed"] == []
    # a second undo of the same removal is an error, not a duplicate
    assert client.post(f"/api/trips/{t['id']}/removed/{removal['id']}/restore").status_code == 404


def test_bulk_remove_is_one_undo(client, make):
    t, a, cook, shelter, trip = _setup(client, make)
    ids = [trip["items"][0]["id"], trip["items"][3]["id"]]
    trip = client.post(f"/api/trips/{t['id']}/items/remove", json={"item_ids": ids}).json()
    assert _names(client, trip) == ["Pot", "Spoon"]
    assert len(trip["removed"]) == 1
    trip = client.post(f"/api/trips/{t['id']}/removed/{trip['removed'][0]['id']}/restore").json()
    assert _names(client, trip) == ["Stove", "Pot", "Spoon", "Tent"]
    tent = trip["items"][3]
    assert tent["count"] == 2 and tent["contributions"][0]["owner_id"] == a["id"]


def test_undo_category_removal_puts_card_back_in_order(client, make):
    t, a, cook, shelter, trip = _setup(client, make)
    trip = client.delete(f"/api/trips/{t['id']}/categories/{cook['id']}").json()
    assert trip["category_ids"] == [shelter["id"]] and _names(client, trip) == ["Tent"]
    trip = client.post(f"/api/trips/{t['id']}/removed/{trip['removed'][-1]['id']}/restore").json()
    assert trip["category_ids"] == [cook["id"], shelter["id"]]
    assert _names(client, trip) == ["Stove", "Pot", "Spoon", "Tent"]


def test_undo_skips_what_the_library_lost(client, make):
    t, a, cook, shelter, trip = _setup(client, make)
    trip = client.delete(f"/api/trips/{t['id']}/categories/{shelter['id']}").json()
    removal = trip["removed"][-1]["id"]
    client.delete(f"/api/categories/{shelter['id']}")
    client.delete(f"/api/users/{a['id']}")
    trip = client.post(f"/api/trips/{t['id']}/removed/{removal}/restore").json()
    tent = trip["items"][-1]
    assert tent["category_id"] == UNCATEGORIZED_ID and tent["contributions"] == []
    assert shelter["id"] not in trip["category_ids"] and a["id"] not in trip["member_ids"]


def test_undo_meal_removal(client, make):
    t = make.trip()
    trip = client.post(f"/api/trips/{t['id']}/meals", json={"new_name": "Pancakes", "day": 0, "slot": "breakfast"}).json()
    trip = client.post(f"/api/trips/{t['id']}/meals", json={"new_name": "Chili", "day": 0, "slot": "dinner"}).json()
    meal = trip["meals"][0]
    trip = client.delete(f"/api/trips/{t['id']}/meals/{meal['id']}").json()
    assert [m["display_name"] for m in trip["meals"]] == ["Chili"]
    trip = client.post(f"/api/trips/{t['id']}/removed/{trip['removed'][-1]['id']}/restore").json()
    assert trip["meals"][0] == meal and len(trip["meals"]) == 2


def test_only_recent_removals_are_kept(client, make):
    t = make.trip()
    for n in range(12):
        trip = client.post(f"/api/trips/{t['id']}/items", json={"new_name": f"Thing {n}"}).json()
        trip = client.delete(f"/api/trips/{t['id']}/items/{trip['items'][0]['id']}").json()
    assert len(trip["removed"]) == 10


def test_clone_does_not_copy_removals(client, make):
    t, *_ , trip = _setup(client, make)
    client.delete(f"/api/trips/{t['id']}/items/{trip['items'][0]['id']}")
    clone = client.post(f"/api/trips/{t['id']}/clone", json={"display_name": "Again"}).json()
    assert clone["removed"] == []
