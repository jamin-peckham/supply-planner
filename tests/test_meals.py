"""Meal planner: library meals, meals in a trip's day slots, and their ingredient checklists."""


def add_meal(client, trip_id, **body):
    r = client.post(f"/api/trips/{trip_id}/meals", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def meal_of(trip, name):
    return next(m for m in trip["meals"] if m["display_name"] == name)


def names(meal):
    return [(x["name"], x["amount"], x["checked"]) for x in meal["ingredients"]]


def test_library_meal_crud(client):
    r = client.post(
        "/api/meals",
        json={"display_name": "Pasta", "ingredients": [{"name": "Spaghetti", "amount": "1 lb"}, {"name": "spaghetti"}, {"name": " Olive oil "}]},
    )
    assert r.status_code == 201
    meal = r.json()
    assert meal["ingredients"] == [{"name": "Spaghetti", "amount": "1 lb"}, {"name": "Olive oil", "amount": ""}]
    # Ingredients are plain checklist lines, not library supplies.
    assert client.get("/api/supplies").json() == []
    assert client.post("/api/meals", json={"display_name": "X", "ingredients": [{"name": "  "}]}).status_code == 422

    r = client.patch(f"/api/meals/{meal['id']}", json={"display_name": "Pasta night", "ingredients": [{"name": "Penne"}]})
    assert r.json()["display_name"] == "Pasta night" and r.json()["ingredients"] == [{"name": "Penne", "amount": ""}]
    assert client.delete(f"/api/meals/{meal['id']}").status_code == 204
    assert client.get("/api/meals").json() == []


def test_library_meal_brings_its_ingredients_to_the_slot(client, make):
    meal = client.post("/api/meals", json={"display_name": "Tacos", "ingredients": [{"name": "Tortillas", "amount": "12"}, {"name": "Beans"}]}).json()
    trip = make.trip()
    t = add_meal(client, trip["id"], meal_id=meal["id"], day=1, slot="dinner")
    m = meal_of(t, "Tacos")
    assert (m["day"], m["slot"], m["meal_id"]) == (1, "dinner", meal["id"])
    assert names(m) == [("Tortillas", "12", False), ("Beans", "", False)]
    # Meals don't touch the trip's supply items or category cards.
    assert t["items"] == [] and t["category_ids"] == []


def test_new_meal_name_is_saved_to_the_library_and_reused(client, make):
    trip = make.trip()
    add_meal(client, trip["id"], new_name="Oatmeal", slot="breakfast")
    assert [m["display_name"] for m in client.get("/api/meals").json()] == ["Oatmeal"]
    t = add_meal(client, trip["id"], new_name="oatmeal", day=1, slot="breakfast")
    assert len(client.get("/api/meals").json()) == 1
    assert t["meals"][0]["meal_id"] == t["meals"][1]["meal_id"]
    assert client.post(f"/api/trips/{trip['id']}/meals", json={"slot": "lunch"}).status_code == 400
    assert client.post(f"/api/trips/{trip['id']}/meals", json={"new_name": "X", "slot": "brunch"}).status_code == 422


def test_ingredient_checklist(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Chili")
    meal_id = t["meals"][0]["id"]
    base = f"/api/trips/{trip['id']}/meals/{meal_id}"
    client.post(f"{base}/ingredients", json={"name": "Onion", "amount": "2"})
    t = client.post(f"{base}/ingredients", json={"name": "onion"}).json()  # no duplicate
    t = client.post(f"{base}/ingredients", json={"name": "Beans"}).json()
    onion, beans = t["meals"][0]["ingredients"]
    assert names(t["meals"][0]) == [("Onion", "2", False), ("Beans", "", False)]
    # Saved to the library meal too.
    assert client.get("/api/meals").json()[0]["ingredients"] == [{"name": "Onion", "amount": "2"}, {"name": "Beans", "amount": ""}]

    t = client.patch(f"{base}/ingredients/{onion['id']}", json={"checked": True}).json()
    assert names(t["meals"][0])[0] == ("Onion", "2", True)
    t = client.patch(f"{base}/ingredients/{onion['id']}", json={"amount": "3 large"}).json()
    assert names(t["meals"][0])[0] == ("Onion", "3 large", True)
    t = client.put(f"{base}/checked", json={"checked": True}).json()
    assert all(x["checked"] for x in t["meals"][0]["ingredients"])
    t = client.put(f"{base}/checked", json={"checked": False}).json()
    assert not any(x["checked"] for x in t["meals"][0]["ingredients"])
    t = client.delete(f"{base}/ingredients/{beans['id']}").json()
    assert [x["name"] for x in t["meals"][0]["ingredients"]] == ["Onion"]
    assert client.delete(f"{base}/ingredients/{beans['id']}").status_code == 404
    # Checking ingredients never touches the trip's packing totals.
    assert t["items"] == []


def test_move_rename_and_remove_meal(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Burgers")
    meal_id = t["meals"][0]["id"]
    base = f"/api/trips/{trip['id']}/meals/{meal_id}"
    t = client.patch(base, json={"day": 2, "slot": "lunch", "display_name": "Cheeseburgers"}).json()
    assert (t["meals"][0]["day"], t["meals"][0]["slot"], t["meals"][0]["display_name"]) == (2, "lunch", "Cheeseburgers")
    t = client.delete(base).json()
    assert t["meals"] == []
    assert [m["display_name"] for m in client.get("/api/meals").json()] == ["Burgers"]


def test_save_to_library_syncs_name_and_ingredients(client, make):
    trip = make.trip()
    t = add_meal(client, trip["id"], new_name="Stew")
    meal = t["meals"][0]
    base = f"/api/trips/{trip['id']}/meals/{meal['id']}"
    t = client.post(f"{base}/ingredients", json={"name": "Beef"}).json()
    beef = t["meals"][0]["ingredients"][0]
    client.delete(f"{base}/ingredients/{beef['id']}")
    client.post(f"{base}/ingredients", json={"name": "Potatoes", "amount": "4"})
    client.patch(base, json={"display_name": "Veggie stew"})
    lib = client.post(f"{base}/save-to-library").json()
    assert lib["id"] == meal["meal_id"] and lib["display_name"] == "Veggie stew"
    assert lib["ingredients"] == [{"name": "Potatoes", "amount": "4"}]

    # A trip meal whose library meal was deleted gets a new one.
    client.delete(f"/api/meals/{lib['id']}")
    assert client.get(f"/api/trips/{trip['id']}").json()["meals"][0]["meal_id"] is None
    lib2 = client.post(f"{base}/save-to-library").json()
    assert client.get(f"/api/trips/{trip['id']}").json()["meals"][0]["meal_id"] == lib2["id"]


def test_clone_copies_meals_unchecked(client, make):
    alice = make.user("Alice")
    trip = make.trip(member_ids=[alice["id"]])
    t = add_meal(client, trip["id"], new_name="Pancakes", slot="breakfast", owner_id=alice["id"])
    meal_id = t["meals"][0]["id"]
    base = f"/api/trips/{trip['id']}/meals/{meal_id}"
    client.post(f"{base}/ingredients", json={"name": "Flour"})
    client.put(f"{base}/checked", json={"checked": True})
    client.patch(f"/api/trips/{trip['id']}", json={"meal_days": 4})
    copy = client.post(f"/api/trips/{trip['id']}/clone", json={"display_name": "Again"}).json()
    [m] = copy["meals"]
    assert m["id"] != meal_id and m["display_name"] == "Pancakes" and copy["meal_days"] == 4
    assert names(m) == [("Flour", "", False)] and m["owner_id"] == alice["id"]
    fresh = client.post(f"/api/trips/{trip['id']}/clone", json={"display_name": "Fresh", "keep_members": False}).json()
    assert fresh["meals"][0]["owner_id"] is None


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


def test_old_trip_files_load_without_meals(client, make):
    trip = make.trip()
    t = client.get(f"/api/trips/{trip['id']}").json()
    assert t["meals"] == [] and t["meal_days"] == 0
