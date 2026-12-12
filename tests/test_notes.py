def test_add_edit_pin_and_remove_notes(client, make):
    alice, bob = make.user("Alice"), make.user("Bob")
    trip = make.trip(member_ids=[alice["id"], bob["id"]])
    base = f"/api/trips/{trip['id']}/notes"

    t = client.post(base, json={"text": "  Gate code 4512  ", "by": alice["id"]}).json()
    t = client.post(base, json={"text": "Bob drives", "by": bob["id"]}).json()
    assert [n["text"] for n in t["notes"]] == ["Bob drives", "Gate code 4512"]  # newest first, trimmed
    assert t["version"] == trip["version"] + 2
    gate = t["notes"][1]
    assert gate["by"] == alice["id"] and gate["updated_by"] is None and not gate["pinned"]

    t = client.patch(f"{base}/{gate['id']}", json={"text": "Gate code 4512#", "by": bob["id"], "pinned": True}).json()
    gate = next(n for n in t["notes"] if n["id"] == gate["id"])
    assert gate["text"] == "Gate code 4512#" and gate["pinned"] and gate["updated_by"] == bob["id"]

    # Saving the same text is a no-op (no version bump, watchers don't refetch)
    again = client.patch(f"{base}/{gate['id']}", json={"text": "Gate code 4512#", "by": bob["id"]}).json()
    assert again["version"] == t["version"]

    # The author editing their own note doesn't show as "edited by"
    t = client.patch(f"{base}/{gate['id']}", json={"text": "Gate 4512", "by": alice["id"]}).json()
    assert next(n for n in t["notes"] if n["id"] == gate["id"])["updated_by"] is None

    t = client.delete(f"{base}/{gate['id']}").json()
    assert [n["text"] for n in t["notes"]] == ["Bob drives"]
    assert client.delete(f"{base}/{gate['id']}").status_code == 404


def test_note_validation(client, make):
    trip = make.trip()
    base = f"/api/trips/{trip['id']}/notes"
    assert client.post(base, json={"text": "   "}).status_code == 422
    assert client.post(base, json={"text": "x" * 10_001}).status_code == 422
    assert client.post(base, json={"text": "hi", "by": "nobody"}).status_code == 404
    note = client.post(base, json={"text": "hi"}).json()["notes"][0]
    assert client.patch(f"{base}/{note['id']}", json={"text": ""}).status_code == 422
    assert client.patch(f"{base}/missing", json={"pinned": True}).status_code == 404


def test_deleting_user_keeps_their_notes(client, make):
    alice = make.user("Alice")
    trip = make.trip(member_ids=[alice["id"]])
    client.post(f"/api/trips/{trip['id']}/notes", json={"text": "Bring cash", "by": alice["id"]})
    client.delete(f"/api/users/{alice['id']}")
    [note] = client.get(f"/api/trips/{trip['id']}").json()["notes"]
    assert note["text"] == "Bring cash" and note["by"] is None
