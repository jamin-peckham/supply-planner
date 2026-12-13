"""Personal library supplies: one person's own supplies, hidden from everyone else."""


def _setup(client, make):
    a, b = make.user("A"), make.user("B")
    t = make.trip(member_ids=[a["id"], b["id"]])
    retainer = client.post("/api/supplies", json={"display_name": "Retainer", "personal_to": a["id"]}).json()
    return a, b, f"/api/trips/{t['id']}", retainer


def test_only_the_owner_lists_a_personal_supply(client, make):
    a, b, base, retainer = _setup(client, make)
    make.supply("Tent")
    names = lambda viewer: [s["display_name"] for s in client.get(f"/api/supplies?viewer_id={viewer}").json()]
    assert names(a["id"]) == ["Retainer", "Tent"]
    assert names(b["id"]) == ["Tent"]
    assert len(client.get("/api/supplies").json()) == 2  # no viewer: everything


def test_personal_supply_is_never_per_person(client, make):
    a, *_ = _setup(client, make)
    s = client.post("/api/supplies", json={"display_name": "Pillow", "per_person": True, "personal_to": a["id"]}).json()
    assert s["per_person"] is False


def test_adding_a_personal_supply_makes_a_personal_item(client, make):
    a, b, base, retainer = _setup(client, make)
    item = client.post(f"{base}/items", json={"supply_id": retainer["id"]}).json()["items"][0]
    assert item["personal_to"] == a["id"]
    assert [(c["owner_id"], c["count"]) for c in item["contributions"]] == [(a["id"], 1)]
    # adding it again raises the same item
    item = client.post(f"{base}/items", json={"supply_id": retainer["id"]}).json()["items"][0]
    assert item["count"] == 2 and item["contributions"][0]["count"] == 2
    # nobody else can bring it
    r = client.post(f"{base}/items", json={"supply_id": retainer["id"], "owner_id": b["id"]})
    assert r.status_code == 400


def test_names_only_match_supplies_you_can_see(client, make):
    a, b, base, retainer = _setup(client, make)
    # B types the same name: a separate, shared supply is made instead of reusing A's
    trip = client.post(f"{base}/items", json={"new_name": "retainer", "owner_id": b["id"]}).json()
    theirs = trip["items"][0]
    assert theirs["supply_id"] != retainer["id"] and theirs["personal_to"] is None
    # A typing it gets their own supply back
    trip = client.post(f"{base}/items", json={"new_name": "Retainer", "owner_id": a["id"]}).json()
    assert {i["supply_id"] for i in trip["items"] if i["personal_to"] == a["id"]} == {retainer["id"]}


def test_a_new_name_added_just_for_me_is_a_personal_supply(client, make):
    a, b, base, _ = _setup(client, make)
    trip = client.post(f"{base}/items", json={"new_name": "Night guard", "owner_id": a["id"], "personal": True}).json()
    supply = client.get(f"/api/supplies/{trip['items'][0]['supply_id']}").json()
    assert supply["personal_to"] == a["id"]


def test_make_personal_and_share_again(client, make):
    a, b, base, _ = _setup(client, make)
    s = make.supply("Book")
    s = client.patch(f"/api/supplies/{s['id']}", json={"personal_to": b["id"]}).json()
    assert s["personal_to"] == b["id"]
    s = client.patch(f"/api/supplies/{s['id']}", json={"default_count": 2}).json()
    assert s["personal_to"] == b["id"]  # other edits keep it personal
    s = client.patch(f"/api/supplies/{s['id']}", json={"personal_to": None}).json()
    assert s["personal_to"] is None
    assert client.patch(f"/api/supplies/{s['id']}", json={"personal_to": "nobody"}).status_code == 404


def test_standard_set_adds_personal_supply_only_for_a_member_owner(client, make):
    a, b, base, retainer = _setup(client, make)
    tent = make.supply("Tent")
    cid = tent["default_category_id"]
    sset = client.post(
        "/api/standard-sets",
        json={"display_name": "Base", "supplies": [{"supply_id": s["id"], "category_id": cid} for s in (tent, retainer)]},
    ).json()
    trip = client.post(f"{base}/apply-set/{sset['id']}").json()
    assert [(i["supply_id"], i["personal_to"]) for i in trip["items"]] == [(tent["id"], None), (retainer["id"], a["id"])]
    trip = client.post(f"{base}/apply-set/{sset['id']}").json()
    assert len(trip["items"]) == 2  # applying again adds nothing
    other = make.trip("Solo", member_ids=[b["id"]])
    trip = client.post(f"/api/trips/{other['id']}/apply-set/{sset['id']}").json()
    assert [i["supply_id"] for i in trip["items"]] == [tent["id"]]


def test_forgotten_personal_supply_reminds_only_its_owner(client, make):
    a, b, base, retainer = _setup(client, make)
    client.post(f"{base}/forgotten", json={"supply_id": retainer["id"], "by": a["id"]})
    other = make.trip("Next", member_ids=[a["id"], b["id"]])
    path = f"/api/trips/{other['id']}/reminders"
    assert [s["id"] for s in client.get(f"{path}?viewer_id={a['id']}").json()] == [retainer["id"]]
    assert client.get(f"{path}?viewer_id={b['id']}").json() == []
    # a clone brings it back as A's own item, but only with A along
    clone = client.post(f"{base}/clone", json={"display_name": "Again", "keep_members": True}).json()
    assert [(i["supply_id"], i["personal_to"]) for i in clone["items"]] == [(retainer["id"], a["id"])]
    clone = client.post(f"{base}/clone", json={"display_name": "Again 2", "keep_members": False}).json()
    assert clone["items"] == []


def test_deleting_the_owner_removes_their_supplies(client, make):
    a, b, base, retainer = _setup(client, make)
    client.delete(f"/api/users/{a['id']}")
    assert client.get(f"/api/supplies/{retainer['id']}").status_code == 404
