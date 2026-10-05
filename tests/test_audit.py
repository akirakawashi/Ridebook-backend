"""The audit log, tested for what it is kept for: reconstructing the history of one thing."""

from httpx import AsyncClient

from tests.conftest import TripFactory


async def test_history_of_one_trip_is_reachable_by_its_id(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """The question asked of a log is always «what happened to this trip», never «what happened»."""
    trip = await make_trip()
    other = await make_trip(departure_at="2030-10-05T08:00:00Z")
    await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)

    history = await client.get(
        "/api/v1/admin/audit",
        params={"target": trip["trip_id"]},
        headers=admin_headers,
    )

    assert history.status_code == 200
    body = history.json()
    assert [item["action"] for item in body["items"]] == ["trip_cancelled", "trip_created"]
    assert body["total"] == 2
    assert all(item["target_id"] == trip["trip_id"] for item in body["items"])
    assert other["trip_id"] not in {item["target_id"] for item in body["items"]}


async def test_an_entry_carries_both_sides_of_the_change(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """Without a before and an after, the log answers «something changed», which answers nothing."""
    trip = await make_trip(seats=10)
    await client.post(f"/api/v1/admin/trips/{trip['trip_id']}/cancel", headers=admin_headers)

    [cancelled, created] = (
        await client.get("/api/v1/admin/audit", params={"target": trip["trip_id"]}, headers=admin_headers)
    ).json()["items"]

    assert created["before"] is None
    assert created["after"]["total_seats"] == 10
    assert cancelled["before"]["status"] == "scheduled"
    assert cancelled["after"]["status"] == "cancelled"


async def test_the_feed_is_filtered_by_action_and_paginated(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    for hour in (8, 9, 10):
        await make_trip(departure_at=f"2030-11-01T{hour:02d}:00:00Z")

    created = await client.get(
        "/api/v1/admin/audit",
        params={"action": "trip_created", "limit": 2},
        headers=admin_headers,
    )
    cancelled = await client.get(
        "/api/v1/admin/audit",
        params={"action": "trip_cancelled"},
        headers=admin_headers,
    )

    assert created.json()["total"] == 3
    assert len(created.json()["items"]) == 2
    assert cancelled.json()["items"] == []


async def test_audit_requires_dispatcher(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/admin/audit")).status_code == 401
