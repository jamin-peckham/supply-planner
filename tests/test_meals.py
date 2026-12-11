"""Meal planner: library meals, meals in a trip's day slots, and their ingredients."""


def add_meal(client, trip_id, **body):
    r = client.post(f"/api/trips/{trip_id}/meals", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def ingredients(trip, meal_id):
    return [i for i in trip["items"] if i["meal_id"] == meal_id]


def test_library_meal_crud_creates_ingredient_supplies(client, make):
    oil = make.supply("Olive oil")
    r = client.post(
        "/api/meals",
        json={
            "display_name": "Pasta",
            "ingredients": [{"supply_id": oil["id"]}, {"new_name": "Spaghetti", "count": 2}, {"new_name": "spaghetti"}],
        },
    )
    assert r.status_code == 201
    meal = r.json()
    supplies = {s["display_name"]: s for s in client.get("/api/supplies").json()}
    assert [(x["supply_id"], x["count"]) for x in meal["ingredients"]] == [(oil["id"], 1), (supplies["Spaghetti"]["id"], 3)]
    # New ingredient names land in the Ingredients category; existing supplies keep theirs.
    cats = {c["id"]: c["display_name"] for c in client.get("/api/categories").json()}
    assert cats[supplies["Spaghetti"]["default_category_id"]] == "Ingredients"

    r = client.patch(f"/api/meals/{meal['id']}", json={"display_name": "Pasta night", "ingredients": [{"supply_id": oil["id"], "count": 1}]})
    assert r.json()["display_name"] == "Pasta night" and len(r.json()["ingredients"]) == 1
    assert client.delete(f"/api/meals/{meal['id']}").status_code == 204
    assert client.get("/api/meals").json() == []


def test_supply_used_by_meal_is_archived_not_deleted(client, make):
    salt = make.supply("Salt")
    client.post("/api/meals", json={"display_name": "Eggs", "ingredients": [{"supply_id": salt["id"]}]})
    assert client.delete(f"/api/supplies/{salt['id']}").json() == {"archived": True, "deleted": False}


def test_library_meal_brings_its_ingredients_to_the_slot(client, make):
    meal = client.post("/api/meals", json={"display_name": "Tacos", "ingredients": [{"new_name": "Tortillas", "count": 12}, {"new_name": "Beans"}]}).json()
    trip = make.trip()
    t = add_meal(client, trip["id"], meal_id=meal["id"], day=1, slot="dinner")
    [m] = t["meals"]
    assert (m["display_name"], m["day"], m["slot"], m["meal_id"]) == ("Tacos", 1, "dinner", meal["id"])
    items = ingredients(t, m["id"])
    assert sorted(i["count"] for i in items) == [1, 12]
    # Ingredients are not on any category card.
    assert t["category_ids"] == []


def test_new_meal_name_is_saved_to_the_library_and_reused(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Oatmeal", slot="breakfast")
    assert [m["display_name"] for m in client.get("/api/meals").json()] == ["Oatmeal"]
    t = add_meal(client, trip["id"], new_name="oatmeal", day=1, slot="breakfast")
    assert len(client.get("/api/meals").json()) == 1
    assert t["meals"][0]["meal_id"] == t["meals"][1]["meal_id"]
    assert client.post(f"/api/trips/{trip['id']}/meals", json={"slot": "lunch"}).status_code == 400
    assert client.post(f"/api/trips/{trip['id']}/meals", json={"new_name": "X", "slot": "brunch"}).status_code == 422


def test_ingredient_has_the_item_lifecycle(client, make):
    alice = make.user("Alice")
    trip = make.trip(member_ids=[alice["id"]])
    t = add_meal(client, trip["id"], new_name="Chili", slot="dinner")
    meal_id = t["meals"][0]["id"]
    t = client.post(f"/api/trips/{trip['id']}/meals/{meal_id}/ingredients", json={"new_name": "Onion", "count": 2}).json()
    [item] = ingredients(t, meal_id)
    assert item["count"] == 2 and item["contributions"] == []
    # Saved to the library meal too.
    [lib] = client.get("/api/meals").json()
    assert [x["supply_id"] for x in lib["ingredients"]] == [item["supply_id"]]

    base = f"/api/trips/{trip['id']}/items/{item['id']}"
    t = client.put(f"{base}/contributions/{alice['id']}", json={}).json()
    c = ingredients(t, meal_id)[0]["contributions"][0]
    assert (c["count"], c["status"], c["packed"]) == (2, "needed", False)
    t = client.put(f"{base}/contributions/{alice['id']}", json={"packed": True}).json()
    assert ingredients(t, meal_id)[0]["contributions"][0]["status"] == "owned"
    # Editing an ingredient (even its category) never puts it on a card.
    cat = make.category("Food")
    t = client.patch(base, json={"category_id": cat["id"], "notes": "red"}).json()
    assert t["category_ids"] == [] and ingredients(t, meal_id)[0]["notes"] == "red"
    # It can't be dragged onto a card either.
    r = client.post(f"/api/trips/{trip['id']}/items/move", json={"item_ids": [item["id"]], "category_id": cat["id"]})
    assert r.status_code == 400


def test_ingredient_with_owner_and_duplicates(client, make):
    bob = make.user("Bob")
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Soup")
    meal_id = t["meals"][0]["id"]
    path = f"/api/trips/{trip['id']}/meals/{meal_id}/ingredients"
    t = client.post(path, json={"new_name": "Carrots", "owner_id": bob["id"], "status": "owned"}).json()
    t = client.post(path, json={"new_name": "carrots"}).json()
    [item] = ingredients(t, meal_id)
    assert item["contributions"][0]["owner_id"] == bob["id"]
    assert bob["id"] in t["member_ids"]


def test_card_and_meal_items_stay_separate(client, make):
    food = make.category("Food")
    salt = make.supply("Salt", category_id=food["id"])
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Eggs")
    meal_id = t["meals"][0]["id"]
    client.post(f"/api/trips/{trip['id']}/meals/{meal_id}/ingredients", json={"supply_id": salt["id"]})
    # Adding the same supply to the card makes a separate card item.
    t = client.post(f"/api/trips/{trip['id']}/items", json={"supply_id": salt["id"]}).json()
    assert len(t["items"]) == 2 and t["category_ids"] == [food["id"]]
    # Removing the card leaves the meal's salt alone; packing the card doesn't touch it.
    t = client.delete(f"/api/trips/{trip['id']}/categories/{food['id']}").json()
    assert [i["meal_id"] for i in t["items"]] == [meal_id]
    # Deleting the category doesn't conjure an Uncategorized card for an ingredient.
    client.delete(f"/api/categories/{food['id']}")
    t = client.get(f"/api/trips/{trip['id']}").json()
    assert t["category_ids"] == []
    # Saving the trip as a set skips ingredients.
    sset = client.post(f"/api/standard-sets/from-trip/{trip['id']}").json()
    assert sset["supplies"] == []


def test_move_rename_and_remove_meal(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Burgers")
    meal_id = t["meals"][0]["id"]
    client.post(f"/api/trips/{trip['id']}/meals/{meal_id}/ingredients", json={"new_name": "Buns"})
    t = client.patch(f"/api/trips/{trip['id']}/meals/{meal_id}", json={"day": 2, "slot": "lunch", "display_name": "Cheeseburgers"}).json()
    assert (t["meals"][0]["day"], t["meals"][0]["slot"], t["meals"][0]["display_name"]) == (2, "lunch", "Cheeseburgers")
    t = client.delete(f"/api/trips/{trip['id']}/meals/{meal_id}").json()
    assert t["meals"] == [] and t["items"] == []
    # The library meal stays.
    assert [m["display_name"] for m in client.get("/api/meals").json()] == ["Burgers"]


def test_save_to_library_syncs_name_and_ingredients(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Stew")
    meal = t["meals"][0]
    base = f"/api/trips/{trip['id']}/meals/{meal['id']}"
    t = client.post(f"{base}/ingredients", json={"new_name": "Beef", "count": 2}).json()
    beef = ingredients(t, meal["id"])[0]
    client.delete(f"/api/trips/{trip['id']}/items/{beef['id']}")
    client.post(f"{base}/ingredients", json={"new_name": "Potatoes", "count": 4})
    client.patch(base, json={"display_name": "Veggie stew"})
    lib = client.post(f"{base}/save-to-library").json()
    assert lib["id"] == meal["meal_id"] and lib["display_name"] == "Veggie stew"
    assert [x["count"] for x in lib["ingredients"]] == [4]

    # A trip meal whose library meal was deleted gets a new one.
    client.delete(f"/api/meals/{lib['id']}")
    t = client.get(f"/api/trips/{trip['id']}").json()
    assert t["meals"][0]["meal_id"] is None
    lib2 = client.post(f"{base}/save-to-library").json()
    assert client.get(f"/api/trips/{trip['id']}").json()["meals"][0]["meal_id"] == lib2["id"]


def test_clone_copies_meals_and_ingredients(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Pancakes", slot="breakfast")
    meal_id = t["meals"][0]["id"]
    client.post(f"/api/trips/{trip['id']}/meals/{meal_id}/ingredients", json={"new_name": "Flour"})
    client.patch(f"/api/trips/{trip['id']}", json={"meal_days": 4})
    copy = client.post(f"/api/trips/{trip['id']}/clone", json={"display_name": "Again"}).json()
    [m] = copy["meals"]
    assert m["id"] != meal_id and m["display_name"] == "Pancakes" and copy["meal_days"] == 4
    assert [i["meal_id"] for i in copy["items"]] == [m["id"]]


def test_old_trip_files_load_without_meals(client, make):
    trip = make.trip()
    t = client.get(f"/api/trips/{trip['id']}").json()
    assert t["meals"] == [] and t["meal_days"] == 0


def test_meal_owner(client, make):
    alice, bob = make.user("Alice"), make.user("Bob")
    trip = make.trip(member_ids=[alice["id"]])
    t = add_meal(client, trip["id"], new_name="Curry", owner_id=bob["id"])
    meal = t["meals"][0]
    assert meal["owner_id"] == bob["id"] and bob["id"] in t["member_ids"]  # the owner joins
    base = f"/api/trips/{trip['id']}/meals/{meal['id']}"
    t = client.patch(base, json={"owner_id": alice["id"]}).json()
    assert t["meals"][0]["owner_id"] == alice["id"]
    t = client.patch(base, json={"display_name": "Red curry"}).json()  # unset fields keep the owner
    assert t["meals"][0]["owner_id"] == alice["id"]
    t = client.patch(base, json={"owner_id": None}).json()
    assert t["meals"][0]["owner_id"] is None
    assert client.patch(base, json={"owner_id": "nobody"}).status_code == 404

    # Leaving the trip, or being deleted, clears ownership.
    client.patch(base, json={"owner_id": bob["id"]})
    t = client.delete(f"/api/trips/{trip['id']}/members/{bob['id']}").json()
    assert t["meals"][0]["owner_id"] is None
    client.patch(base, json={"owner_id": alice["id"]})
    client.delete(f"/api/users/{alice['id']}")
    assert client.get(f"/api/trips/{trip['id']}").json()["meals"][0]["owner_id"] is None


def test_owner_claims_short_ingredients(client, make):
    alice, bob = make.user("Alice"), make.user("Bob")
    trip = make.trip(member_ids=[alice["id"], bob["id"]])
    t = add_meal(client, trip["id"], new_name="Burritos")
    meal_id = t["meals"][0]["id"]
    base = f"/api/trips/{trip['id']}/meals/{meal_id}"
    assert client.post(f"{base}/claim").status_code == 400  # no owner yet
    client.post(f"{base}/ingredients", json={"new_name": "Tortillas", "count": 8})
    client.post(f"{base}/ingredients", json={"new_name": "Rice", "owner_id": bob["id"]})
    t = client.post(f"{base}/ingredients", json={"new_name": "Salsa", "count": 3}).json()
    salsa = next(i for i in ingredients(t, meal_id) if i["count"] == 3)
    client.put(f"/api/trips/{trip['id']}/items/{salsa['id']}/contributions/{alice['id']}", json={"count": 1})
    client.patch(base, json={"owner_id": alice["id"]})
    t = client.post(f"{base}/claim").json()
    claims = {i["count"]: {c["owner_id"]: c["count"] for c in i["contributions"]} for i in ingredients(t, meal_id)}
    assert claims[8] == {alice["id"]: 8}
    assert claims[1] == {bob["id"]: 1}  # already covered: left alone
    assert claims[3] == {alice["id"]: 3}  # topped up
