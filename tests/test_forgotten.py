"""What did I forget? Logging per trip, and feeding it back into later trips."""

from app.models import UNCATEGORIZED_ID
from tests.test_mcp import call


def log(client, trip_id, **body):
    r = client.post(f"/api/trips/{trip_id}/forgotten", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_log_by_name_or_id_and_dedupe(client, make):
    me = make.user("Kim")
    s = make.supply("Sunscreen")
    t = make.trip("Beach")
    trip = log(client, t["id"], supply_id=s["id"], by=me["id"])
    assert [(f["supply_id"], f["by"]) for f in trip["forgotten"]] == [(s["id"], me["id"])]
    assert trip["version"] == 1
    # same supply again (by name, any case) is a no-op
    trip = log(client, t["id"], new_name="sunscreen")
    assert len(trip["forgotten"]) == 1 and trip["version"] == 1
    # a new name becomes a library supply
    trip = log(client, t["id"], new_name="Bug spray")
    names = {x["display_name"] for x in client.get("/api/supplies").json()}
    assert names == {"Sunscreen", "Bug spray"}
    assert len(trip["forgotten"]) == 2
    # forgotten items aren't added to the trip itself
    assert trip["items"] == []


def test_remove_forgotten_and_errors(client, make):
    t = make.trip()
    trip = log(client, t["id"], new_name="Headlamp")
    entry = trip["forgotten"][0]["id"]
    trip = client.delete(f"/api/trips/{t['id']}/forgotten/{entry}").json()
    assert trip["forgotten"] == []
    assert client.delete(f"/api/trips/{t['id']}/forgotten/{entry}").status_code == 404
    assert client.post(f"/api/trips/{t['id']}/forgotten", json={}).status_code == 400
    assert client.post(f"/api/trips/{t['id']}/forgotten", json={"new_name": "x", "by": "nobody"}).status_code == 404


def test_reminders_on_other_trips(client, make):
    s1, s2 = make.supply("Sunscreen"), make.supply("Headlamp")
    past, nxt = make.trip("Beach"), make.trip("Lake")
    log(client, past["id"], supply_id=s1["id"])
    log(client, past["id"], supply_id=s2["id"])
    names = lambda tid: [s["display_name"] for s in client.get(f"/api/trips/{tid}/reminders").json()]
    assert names(nxt["id"]) == ["Headlamp", "Sunscreen"]
    assert names(past["id"]) == []  # not reminded about its own
    # on the trip already: no reminder
    client.post(f"/api/trips/{nxt['id']}/items", json={"supply_id": s2["id"]})
    assert names(nxt["id"]) == ["Sunscreen"]
    # skipped for this trip, then resumed
    trip = client.put(f"/api/trips/{nxt['id']}/reminders", json={"supply_id": s1["id"]}).json()
    assert trip["skipped_reminders"] == [s1["id"]]
    assert names(nxt["id"]) == []
    client.put(f"/api/trips/{nxt['id']}/reminders", json={"supply_id": s1["id"], "skipped": False})
    assert names(nxt["id"]) == ["Sunscreen"]


def test_clone_brings_forgotten_items_along(client, make):
    cat = make.category("Health")
    s = make.supply("Sunscreen", cat["id"], default_count=2)
    stove = make.supply("Stove")
    t = make.trip("Beach")
    client.post(f"/api/trips/{t['id']}/items", json={"supply_id": stove["id"]})
    log(client, t["id"], supply_id=s["id"])
    log(client, t["id"], supply_id=stove["id"])  # forgot to pack something on the list
    new = client.post(f"/api/trips/{t['id']}/clone", json={"display_name": "Beach 2"}).json()
    assert [(i["supply_id"], i["category_id"], i["count"]) for i in new["items"]] == [
        (stove["id"], UNCATEGORIZED_ID, 1),
        (s["id"], cat["id"], 2),
    ]
    assert new["category_ids"] == [UNCATEGORIZED_ID, cat["id"]]
    assert new["forgotten"] == []


def test_forgotten_supply_is_archived_not_deleted_and_user_cleanup(client, make):
    u = make.user("Kim")
    s = make.supply("Sunscreen")
    t = make.trip()
    log(client, t["id"], supply_id=s["id"], by=u["id"])
    assert client.delete(f"/api/supplies/{s['id']}").json()["archived"] is True
    client.delete(f"/api/users/{u['id']}")
    trip = client.get(f"/api/trips/{t['id']}").json()
    assert trip["forgotten"][0]["by"] is None


def test_mcp_log_forgotten_and_gaps(client):
    call("create_user", name="Kim")
    call("create_trip", name="Beach")
    call("create_trip", name="Lake")
    trip = call("log_forgotten", trip="Beach", items=["Sunscreen", "Hat"], who="Kim")
    assert trip["forgotten"] == ["Sunscreen", "Hat"]
    assert call("trip_gaps", trip="Lake")["forgotten_before"] == ["Hat", "Sunscreen"]
    assert call("trip_gaps", trip="Beach")["forgotten_before"] == []
