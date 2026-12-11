"""Personal items: an item kept to one person, separate from the group's list."""


def _setup(client, make):
    s = make.supply("Sunscreen")
    a, b = make.user("A"), make.user("B")
    t = make.trip(member_ids=[a["id"], b["id"]])
    base = f"/api/trips/{t['id']}"
    return s, a, b, base


def test_add_personal_item_is_separate_from_the_shared_one(client, make):
    s, a, b, base = _setup(client, make)
    client.post(f"{base}/items", json={"supply_id": s["id"]})
    trip = client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True}).json()
    shared, mine = trip["items"]
    assert shared["personal_to"] is None and shared["count"] == 1
    assert mine["personal_to"] == a["id"]
    assert mine["contributions"] == [{"owner_id": a["id"], "count": 1, "status": "needed", "packed": False}]
    # adding it again as personal raises my item, not the shared one
    trip = client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True}).json()
    assert [i["count"] for i in trip["items"]] == [1, 2]
    assert trip["items"][1]["contributions"][0]["count"] == 2


def test_personal_needs_an_owner(client, make):
    s, a, b, base = _setup(client, make)
    assert client.post(f"{base}/items", json={"supply_id": s["id"], "personal": True}).status_code == 400


def test_make_personal_and_share_again(client, make):
    s, a, b, base = _setup(client, make)
    item = client.post(f"{base}/items", json={"supply_id": s["id"], "count": 2}).json()["items"][0]
    path = f"{base}/items/{item['id']}"
    item = client.patch(path, json={"personal_to": a["id"]}).json()["items"][0]
    assert item["personal_to"] == a["id"]
    assert item["contributions"] == [{"owner_id": a["id"], "count": 2, "status": "needed", "packed": False}]
    item = client.patch(path, json={"personal_to": None}).json()["items"][0]
    assert item["personal_to"] is None and len(item["contributions"]) == 1  # A still brings it


def test_cannot_make_personal_while_others_bring_it(client, make):
    s, a, b, base = _setup(client, make)
    item = client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": b["id"]}).json()["items"][0]
    assert client.patch(f"{base}/items/{item['id']}", json={"personal_to": a["id"]}).status_code == 400
    assert client.patch(f"{base}/items/{item['id']}", json={"personal_to": b["id"]}).status_code == 200


def test_per_person_item_becomes_a_single_one(client, make):
    s, a, b, base = _setup(client, make)
    item = client.post(f"{base}/items", json={"supply_id": s["id"], "per_person": True}).json()["items"][0]
    item = client.patch(f"{base}/items/{item['id']}", json={"personal_to": a["id"]}).json()["items"][0]
    assert item["per_person"] is False and item["count"] == 1
    assert client.patch(f"{base}/items/{item['id']}", json={"per_person": True}).status_code == 400


def test_only_the_owner_claims_a_personal_item(client, make):
    s, a, b, base = _setup(client, make)
    item = client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True}).json()["items"][0]
    path = f"{base}/items/{item['id']}"
    assert client.put(f"{path}/contributions/{b['id']}", json={}).status_code == 400
    assert client.delete(f"{path}/contributions/{a['id']}").status_code == 400
    assert client.patch(path, json={"contributions": []}).status_code == 400
    # the owner's claim and the count move together
    item = client.put(f"{path}/contributions/{a['id']}", json={"count": 3, "packed": True}).json()["items"][0]
    assert item["count"] == 3 and item["contributions"][0]["packed"] is True
    item = client.patch(path, json={"count": 2}).json()["items"][0]
    assert item["count"] == 2 and item["contributions"][0]["count"] == 2


def test_personal_items_leave_with_their_owner(client, make):
    s, a, b, base = _setup(client, make)
    client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True})
    client.post(f"{base}/items", json={"new_name": "Tent", "owner_id": a["id"]})
    trip = client.delete(f"{base}/members/{a['id']}").json()
    assert [i["personal_to"] for i in trip["items"]] == [None]
    assert trip["items"][0]["contributions"] == []


def test_clone_keeps_personal_items_with_members(client, make):
    s, a, b, base = _setup(client, make)
    client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True, "count": 2})
    client.post(f"{base}/items", json={"new_name": "Tent"})
    body = {"display_name": "Again", "keep_members": True, "keep_owners": False}
    clone = client.post(f"{base}/clone", json=body).json()
    mine = next(i for i in clone["items"] if i["personal_to"])
    assert mine["personal_to"] == a["id"]
    assert mine["contributions"] == [{"owner_id": a["id"], "count": 2, "status": "needed", "packed": False}]
    clone = client.post(f"{base}/clone", json={**body, "keep_members": False}).json()
    assert [i["personal_to"] for i in clone["items"]] == [None]


def test_standard_set_from_trip_skips_personal_items(client, make):
    s, a, b, base = _setup(client, make)
    client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True})
    tent = client.post(f"{base}/items", json={"new_name": "Tent"}).json()["items"][1]
    trip_id = base.rsplit("/", 1)[1]
    sset = client.post(f"/api/standard-sets/from-trip/{trip_id}?display_name=Base").json()
    assert [x["supply_id"] for x in sset["supplies"]] == [tent["supply_id"]]


def test_pack_all_leaves_other_peoples_personal_items(client, make):
    s, a, b, base = _setup(client, make)
    client.post(f"{base}/items", json={"supply_id": s["id"], "owner_id": a["id"], "personal": True})
    client.post(f"{base}/items", json={"new_name": "Tent", "owner_id": b["id"]})
    cid = client.get(base).json()["category_ids"][0]
    trip = client.put(f"{base}/categories/{cid}/packed", json={"packed": True, "viewer_id": b["id"]}).json()
    assert [i["contributions"][0]["packed"] for i in trip["items"]] == [False, True]
    trip = client.put(f"{base}/categories/{cid}/packed", json={"packed": True, "viewer_id": a["id"]}).json()
    assert [i["contributions"][0]["packed"] for i in trip["items"]] == [True, True]


def test_mcp_shows_and_sets_personal_items(client, make):
    from app import mcp_server as m

    s, a, b, base = _setup(client, make)
    trip_id = base.rsplit("/", 1)[1]
    view = m.add_items(trip_id, [m.ItemSpec(name="Meds", owner="A", personal=True)])
    item = view["categories"][0]["items"][0]
    assert item["personal_to"] == "A"
    view = m.update_items(trip_id, [m.ItemChange(item=item["id"], personal_to="")])
    assert "personal_to" not in view["categories"][0]["items"][0]
