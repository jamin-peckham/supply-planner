from datetime import date, timedelta

from app import services as svc
from app.models import RestockedIn
from app.storage import get_db

TODAY = date.today()


def _days(n):
    return (TODAY + timedelta(days=n)).isoformat()


def _restock(client, **params):
    return [(r["supply"]["display_name"], r["reason"]) for r in client.get("/api/restock", params=params).json()]


def test_flag_and_restock(client, make):
    alice = make.user("Alice")
    gas = make.supply("Propane")
    flagged = client.put(f"/api/supplies/{gas['id']}/restock", json={"note": "one can left", "by": alice["id"]}).json()
    assert flagged["restock"]["note"] == "one can left"
    assert flagged["restock"]["by"] == alice["id"]
    assert flagged["restock"]["at"] == TODAY.isoformat()
    assert _restock(client) == [("Propane", "low")]

    done = client.post(f"/api/supplies/{gas['id']}/restocked").json()
    assert done["restock"] is None
    assert _restock(client) == []


def test_unflag_and_unknown_user(client, make):
    gas = make.supply("Propane")
    assert client.put(f"/api/supplies/{gas['id']}/restock", json={"by": "nobody"}).status_code == 404
    client.put(f"/api/supplies/{gas['id']}/restock", json={})
    assert client.delete(f"/api/supplies/{gas['id']}/restock").json()["restock"] is None


def test_expiry_dates(client, make):
    sun = make.supply("Sunscreen")
    kit = make.supply("First aid kit")
    later = make.supply("Batteries")
    client.patch(f"/api/supplies/{sun['id']}", json={"expires_on": _days(-1)})
    client.patch(f"/api/supplies/{kit['id']}", json={"expires_on": _days(10)})
    client.patch(f"/api/supplies/{later['id']}", json={"expires_on": _days(300)})
    assert _restock(client) == [("Sunscreen", "expired"), ("First aid kit", "expiring")]
    assert _restock(client, soon_days=5) == [("Sunscreen", "expired")]

    # PATCH with null clears the date; other fields untouched
    cleared = client.patch(f"/api/supplies/{later['id']}", json={"expires_on": None}).json()
    assert cleared["expires_on"] is None


def test_restocked_expiry_rules(client, make):
    sun = make.supply("Sunscreen")
    client.patch(f"/api/supplies/{sun['id']}", json={"expires_on": _days(-1)})
    # no date given: the passed date is dropped
    assert client.post(f"/api/supplies/{sun['id']}/restocked").json()["expires_on"] is None
    # a future date is kept when none is given
    client.patch(f"/api/supplies/{sun['id']}", json={"expires_on": _days(40)})
    assert client.post(f"/api/supplies/{sun['id']}/restocked", json={}).json()["expires_on"] == _days(40)
    # a new date replaces it
    assert client.post(f"/api/supplies/{sun['id']}/restocked", json={"expires_on": _days(365)}).json()["expires_on"] == _days(365)


def test_trip_restock_uses_trip_end(client, make):
    sun = make.supply("Sunscreen")
    other = make.supply("Bug spray")
    client.patch(f"/api/supplies/{sun['id']}", json={"expires_on": _days(20)})
    client.put(f"/api/supplies/{other['id']}/restock", json={})
    trip = make.trip("Beach", start_date=_days(15), end_date=_days(25))
    client.post(f"/api/trips/{trip['id']}/items", json={"supply_id": sun["id"]})
    # expires mid-trip: due for this trip, only "expiring" in general
    assert _restock(client, trip_id=trip["id"]) == [("Sunscreen", "expired")]
    assert ("Sunscreen", "expiring") in _restock(client)
    assert ("Bug spray", "low") in _restock(client)  # not on the trip


def test_personal_supplies_hidden_from_others(client, make):
    alice, bob = make.user("Alice"), make.user("Bob")
    mine = client.post("/api/supplies", json={"display_name": "Contacts", "personal_to": alice["id"]}).json()
    client.put(f"/api/supplies/{mine['id']}/restock", json={"by": alice["id"]})
    assert _restock(client, viewer_id=alice["id"]) == [("Contacts", "low")]
    assert _restock(client, viewer_id=bob["id"]) == []


def test_archived_supplies_left_out(client, make):
    gas = make.supply("Propane")
    client.put(f"/api/supplies/{gas['id']}/restock", json={})
    client.patch(f"/api/supplies/{gas['id']}", json={"archived": True})
    assert _restock(client) == []


def test_restock_date():
    assert svc.restock_date(None, TODAY) == TODAY


def test_mark_restocked_service(client, make):
    gas = make.supply("Propane")
    s = svc.mark_restocked(get_db(), gas["id"], RestockedIn(expires_on=None))
    assert s.expires_on is None and s.restock is None
