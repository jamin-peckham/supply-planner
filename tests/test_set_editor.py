"""Editing a standard set in place: rows (supply on a card) and cards."""

from app.models import UNCATEGORIZED_ID


def _set(client, **kw):
    return client.post("/api/standard-sets", json={"display_name": "Basics", **kw}).json()


def rows(sset):
    return [(r["supply_id"], r["category_id"], r["count"]) for r in sset["supplies"]]


def test_add_supply_by_id_and_by_new_name(client, make):
    cook = make.category("Cooking")
    stove = make.supply("Stove", cook["id"], default_count=2)
    s = _set(client)
    s = client.post(f"/api/standard-sets/{s['id']}/supplies", json={"supply_id": stove["id"]}).json()
    assert rows(s) == [(stove["id"], cook["id"], 2)]  # default card and count
    assert s["category_ids"] == [cook["id"]]

    s = client.post(f"/api/standard-sets/{s['id']}/supplies", json={"new_name": "Pot", "category_id": cook["id"]}).json()
    pot = next(x for x in client.get("/api/supplies").json() if x["display_name"] == "Pot")
    assert pot["default_category_id"] == cook["id"]
    assert rows(s)[-1] == (pot["id"], cook["id"], 1)


def test_re_adding_raises_the_count(client, make):
    stove = make.supply("Stove", default_count=2)
    s = _set(client)
    for _ in range(2):
        s = client.post(f"/api/standard-sets/{s['id']}/supplies", json={"supply_id": stove["id"], "count": 3}).json()
    assert rows(s) == [(stove["id"], UNCATEGORIZED_ID, 6)]


def test_add_before_a_row_and_set_count(client, make):
    a, b, c = (make.supply(n) for n in "ABC")
    s = _set(client)
    for x in (a, b):
        s = client.post(f"/api/standard-sets/{s['id']}/supplies", json={"supply_id": x["id"]}).json()
    before = {"supply_id": b["id"], "category_id": UNCATEGORIZED_ID}
    s = client.post(f"/api/standard-sets/{s['id']}/supplies", json={"supply_id": c["id"], "before": before}).json()
    assert [r[0] for r in rows(s)] == [a["id"], c["id"], b["id"]]

    s = client.put(f"/api/standard-sets/{s['id']}/supplies/count", json={**before, "count": 5}).json()
    assert rows(s)[-1] == (b["id"], UNCATEGORIZED_ID, 5)
    r = client.put(f"/api/standard-sets/{s['id']}/supplies/count", json={**before, "count": 0})
    assert r.status_code == 422


def test_move_rows_between_cards_merges_duplicates(client, make):
    cook, camp = make.category("Cooking"), make.category("Camp")
    stove, lamp = make.supply("Stove", cook["id"]), make.supply("Lamp", camp["id"])
    s = _set(
        client,
        supplies=[
            {"supply_id": stove["id"], "category_id": cook["id"], "count": 1},
            {"supply_id": lamp["id"], "category_id": camp["id"], "count": 1},
            {"supply_id": stove["id"], "category_id": camp["id"], "count": 2},
        ],
    )
    # Reorder within a card.
    move = {"entries": [{"supply_id": stove["id"], "category_id": camp["id"]}], "category_id": camp["id"],
            "before": {"supply_id": lamp["id"], "category_id": camp["id"]}}
    s = client.post(f"/api/standard-sets/{s['id']}/supplies/move", json=move).json()
    assert [r[:2] for r in rows(s) if r[1] == camp["id"]] == [(stove["id"], camp["id"]), (lamp["id"], camp["id"])]

    # Moving the Camp stove onto Cooking merges with the stove already there.
    move = {"entries": [{"supply_id": stove["id"], "category_id": camp["id"]}], "category_id": cook["id"]}
    s = client.post(f"/api/standard-sets/{s['id']}/supplies/move", json=move).json()
    assert sorted(rows(s)) == sorted([(stove["id"], cook["id"], 3), (lamp["id"], camp["id"], 1)])

    bad = {"entries": [{"supply_id": lamp["id"], "category_id": cook["id"]}], "category_id": cook["id"]}
    assert client.post(f"/api/standard-sets/{s['id']}/supplies/move", json=bad).status_code == 404


def test_remove_rows_and_cards(client, make):
    cook, camp = make.category("Cooking"), make.category("Camp")
    stove, lamp = make.supply("Stove", cook["id"]), make.supply("Lamp", camp["id"])
    s = _set(
        client,
        supplies=[
            {"supply_id": stove["id"], "category_id": cook["id"]},
            {"supply_id": lamp["id"], "category_id": camp["id"]},
        ],
    )
    s = client.post(f"/api/standard-sets/{s['id']}/supplies/remove", json={"entries": [{"supply_id": stove["id"], "category_id": cook["id"]}]}).json()
    assert rows(s) == [(lamp["id"], camp["id"], 1)]
    assert s["category_ids"] == [cook["id"], camp["id"]]  # the empty card stays

    s = client.delete(f"/api/standard-sets/{s['id']}/categories/{camp['id']}").json()
    assert s["category_ids"] == [cook["id"]] and s["supplies"] == []
    assert client.delete(f"/api/standard-sets/{s['id']}/categories/{camp['id']}").status_code == 404


def test_add_and_move_cards(client, make):
    cook = make.category("Cooking")
    s = _set(client)
    s = client.post(f"/api/standard-sets/{s['id']}/categories", json={"category_id": cook["id"]}).json()
    s = client.post(f"/api/standard-sets/{s['id']}/categories", json={"new_name": "First aid"}).json()
    aid = next(c for c in client.get("/api/categories").json() if c["display_name"] == "First aid")
    assert s["category_ids"] == [cook["id"], aid["id"]]
    s = client.post(f"/api/standard-sets/{s['id']}/categories/move", json={"category_id": aid["id"], "before_id": cook["id"]}).json()
    assert s["category_ids"] == [aid["id"], cook["id"]]
    s = client.post(f"/api/standard-sets/{s['id']}/categories/move", json={"category_id": aid["id"]}).json()
    assert s["category_ids"] == [cook["id"], aid["id"]]


def test_new_name_only_reuses_supplies_the_viewer_can_see(client, make):
    alice, bob = make.user("Alice"), make.user("Bob")
    client.post("/api/supplies", json={"display_name": "Pillow", "personal_to": alice["id"]})
    s = _set(client)
    s = client.post(f"/api/standard-sets/{s['id']}/supplies", json={"new_name": "Pillow", "viewer_id": bob["id"]}).json()
    pillows = [x for x in client.get("/api/supplies").json() if x["display_name"] == "Pillow"]
    assert len(pillows) == 2
    bobs = next(x for x in pillows if not x["personal_to"])
    assert rows(s)[0][0] == bobs["id"]
