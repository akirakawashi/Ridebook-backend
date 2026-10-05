"""Driver registry: identity by phone, namesakes allowed, retirement instead of deletion."""

import pytest
from httpx import AsyncClient

from backend.application.types.phones import normalize_phone, phone_fragments
from tests.conftest import TripFactory


def _definition(
    last_name: str = "Иванов",
    first_name: str = "Иван",
    phone: str = "+7 999 123-45-67",
    **overrides: object,
) -> dict:
    return {
        "last_name": last_name,
        "first_name": first_name,
        "middle_name": "Иванович",
        "phone": phone,
        "photo": None,
        "is_public": True,
        **overrides,
    }


async def _create(client: AsyncClient, headers: dict[str, str], definition: dict | None = None) -> dict:
    response = await client.post(
        "/api/v1/admin/drivers",
        json={"definition": definition or _definition()},
        headers=headers,
    )
    response.raise_for_status()
    return response.json()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("+79991234567", "89991234567"),
        ("+79991234567", "9991234567"),
        ("+7 999 123-45-67", "8(999)123 45 67"),
        ("+7-999-123-45-67", "79991234567"),
    ],
)
def test_the_same_number_written_differently_is_one_key(first: str, second: str) -> None:
    """«+7», «8» and ten bare digits are one person, not three."""
    assert normalize_phone(first) == normalize_phone(second)


def test_different_numbers_keep_different_keys() -> None:
    assert normalize_phone("+79991234567") != normalize_phone("+79991234568")


@pytest.mark.parametrize("value", ["", "   ", "12345", "+1 202 555 0143", "не телефон"])
def test_a_number_that_cannot_be_dialled_has_no_key(value: str) -> None:
    """No key means the entry is refused at the edge rather than stored as something unique-looking."""
    assert normalize_phone(value) == ""


async def test_driver_is_created_and_listed(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    driver = await _create(client, admin_headers)

    assert driver["full_name"] == "Иванов Иван Иванович"
    assert driver["phone"] == "+7 999 123-45-67"
    assert driver["is_archived"] is False

    listing = await client.get("/api/v1/admin/drivers", headers=admin_headers)
    assert listing.status_code == 200
    assert [item["driver_id"] for item in listing.json()["items"]] == [driver["driver_id"]]


async def test_the_same_person_cannot_be_entered_twice(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The same number under another name is the same person, whatever the name says."""
    await _create(client, admin_headers)

    duplicate = await client.post(
        "/api/v1/admin/drivers",
        json={"definition": _definition(last_name="Петров", first_name="Пётр", phone="8 999 1234567")},
        headers=admin_headers,
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "DRIVER_PHONE_TAKEN"


@pytest.mark.parametrize("typed", ["+79991234567", "8 (999) 123-45-67", "9991234567", "+7-999-123-45-67"])
async def test_the_number_comes_back_in_one_form_whatever_was_typed(
    client: AsyncClient,
    admin_headers: dict[str, str],
    typed: str,
) -> None:
    """Spelling variety ends at the edge: the registry and the passenger read one form."""
    driver = await _create(client, admin_headers, _definition(phone=typed))

    assert driver["phone"] == "+7 999 123-45-67"


async def test_namesakes_are_allowed(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """Two people can share a full name — that is ordinary; the number is what tells them apart."""
    first = await _create(client, admin_headers)
    second = await _create(client, admin_headers, _definition(phone="+79995556677"))

    assert first["driver_id"] != second["driver_id"]


@pytest.mark.parametrize("phone", ["12345", "+1 202 555 0143", "  -  "])
async def test_an_undialable_number_is_refused(
    client: AsyncClient,
    admin_headers: dict[str, str],
    phone: str,
) -> None:
    response = await client.post(
        "/api/v1/admin/drivers",
        json={"definition": _definition(phone=phone)},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_driver_is_updated_and_keeps_their_number(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    driver = await _create(client, admin_headers)

    updated = await client.put(
        f"/api/v1/admin/drivers/{driver['driver_id']}",
        json={"definition": _definition(last_name="Иванов-Петров", phone="8 999 123 45 67")},
        headers=admin_headers,
    )

    assert updated.status_code == 200
    assert updated.json()["full_name"] == "Иванов-Петров Иван Иванович"


async def test_a_new_number_reaches_the_registry_at_once(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The phone is copied nowhere, so changing it is one edit in one place."""
    driver = await _create(client, admin_headers)

    updated = await client.put(
        f"/api/v1/admin/drivers/{driver['driver_id']}",
        json={"definition": _definition(phone="+7 900 000-11-22")},
        headers=admin_headers,
    )

    assert updated.json()["phone"] == "+7 900 000-11-22"
    fetched = await client.get(f"/api/v1/admin/drivers/{driver['driver_id']}", headers=admin_headers)
    assert fetched.json()["phone"] == "+7 900 000-11-22"


async def test_a_name_of_the_maximum_length_fits(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """The key joins three parts with spaces, and the column has to hold the seams as well."""
    longest = "и" * 100

    created = await client.post(
        "/api/v1/admin/drivers",
        json={"definition": _definition(last_name=longest, first_name=longest, middle_name=longest)},
        headers=admin_headers,
    )

    assert created.status_code == 200
    assert created.json()["full_name"] == f"{longest} {longest} {longest}"


async def test_archived_driver_leaves_the_picker_but_stays_findable(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    driver = await _create(client, admin_headers)

    archived = await client.post(
        f"/api/v1/admin/drivers/{driver['driver_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )
    assert archived.status_code == 200
    assert archived.json()["is_archived"] is True

    default_listing = await client.get("/api/v1/admin/drivers", headers=admin_headers)
    assert default_listing.json()["items"] == []

    with_archived = await client.get(
        "/api/v1/admin/drivers",
        params={"include_archived": "true"},
        headers=admin_headers,
    )
    assert [item["driver_id"] for item in with_archived.json()["items"]] == [driver["driver_id"]]

    restored = await client.post(
        f"/api/v1/admin/drivers/{driver['driver_id']}/archive",
        json={"archived": False},
        headers=admin_headers,
    )
    assert restored.json()["is_archived"] is False


async def test_drivers_are_searched_by_name_and_by_phone(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    ivanov = await _create(client, admin_headers)
    petrov = await _create(
        client,
        admin_headers,
        _definition(last_name="Петров", first_name="Пётр", phone="+79995556677"),
    )

    by_name = await client.get("/api/v1/admin/drivers", params={"query": "петров"}, headers=admin_headers)
    assert [item["driver_id"] for item in by_name.json()["items"]] == [petrov["driver_id"]]

    by_phone = await client.get(
        "/api/v1/admin/drivers", params={"query": "89991234567"}, headers=admin_headers
    )
    assert [item["driver_id"] for item in by_phone.json()["items"]] == [ivanov["driver_id"]]


async def test_a_number_is_found_however_it_is_typed(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """Search must fold a number the way uniqueness folds it, or the two disagree about one person."""
    ivanov = await _create(client, admin_headers)

    for typed in ("+79991234567", "89991234567", "9991234567", "+7 999 123-45-67"):
        found = await client.get("/api/v1/admin/drivers", params={"query": typed}, headers=admin_headers)
        assert [item["driver_id"] for item in found.json()["items"]] == [ivanov["driver_id"]], typed


@pytest.mark.parametrize("typed", ["4567", "999123", "123-45-67", "8999", "+7999"])
async def test_a_number_is_found_by_a_piece_of_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
    typed: str,
) -> None:
    """Nobody types a whole number from memory: they search by its tail or its head, as in a phone book."""
    ivanov = await _create(client, admin_headers)

    found = await client.get("/api/v1/admin/drivers", params={"query": typed}, headers=admin_headers)

    assert [item["driver_id"] for item in found.json()["items"]] == [ivanov["driver_id"]], typed


def test_a_fragment_is_read_both_ways() -> None:
    """A leading «8» in a fragment is either the trunk prefix or an ordinary digit from the tail."""
    assert phone_fragments("8999") == ("8999", "7999")
    assert phone_fragments("4567") == ("4567",)
    assert phone_fragments("+7 999") == ("7999",)
    assert phone_fragments("не цифры") == ()


async def test_a_tail_starting_with_eight_is_still_found(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """«8567» is the tail of a number rather than a trunk prefix, and search has to find that too."""
    driver = await _create(client, admin_headers, _definition(phone="+7 999 123-85-67"))

    found = await client.get("/api/v1/admin/drivers", params={"query": "8567"}, headers=admin_headers)

    assert [item["driver_id"] for item in found.json()["items"]] == [driver["driver_id"]]


async def test_a_wildcard_in_a_search_matches_literally(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await _create(client, admin_headers)

    found = await client.get("/api/v1/admin/drivers", params={"query": "%"}, headers=admin_headers)

    assert found.json()["items"] == []


async def test_the_registry_is_dispatcher_only(client: AsyncClient) -> None:
    """A registry of people is staff data: it cannot be read without the dispatcher password."""
    response = await client.get("/api/v1/admin/drivers")

    assert response.status_code == 401


async def test_the_site_shows_the_team_from_the_registry(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The «О нас» page reads the registry rather than a list of its own: one person, one entry."""
    await _create(
        client,
        admin_headers,
        _definition(role="Старший водитель", experience="15 лет за рулём по Крыму."),
    )

    showcase = await client.get("/api/v1/drivers")

    assert showcase.status_code == 200
    [item] = showcase.json()["items"]
    assert item["full_name"] == "Иванов Иван Иванович"
    assert item["role"] == "Старший водитель"
    assert item["experience"] == "15 лет за рулём по Крыму."


async def test_a_retired_driver_leaves_the_site_by_themselves(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """This is what one shared registry is for: nobody has to strike a leaver off the page by hand."""
    driver = await _create(client, admin_headers)
    assert len((await client.get("/api/v1/drivers")).json()["items"]) == 1

    await client.post(
        f"/api/v1/admin/drivers/{driver['driver_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    assert (await client.get("/api/v1/drivers")).json()["items"] == []


async def test_the_team_page_shows_only_public_drivers_still_working(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The team assembles itself: the tick on the card is the only place it is entered."""
    shown = await _create(client, admin_headers)
    hidden = await _create(
        client,
        admin_headers,
        _definition(last_name="Тихий", phone="+79992223344", is_public=False),
    )
    retired = await _create(
        client,
        admin_headers,
        _definition(last_name="Ушедший", phone="+79993334455"),
    )
    await client.post(
        f"/api/v1/admin/drivers/{retired['driver_id']}/archive",
        json={"archived": True},
        headers=admin_headers,
    )

    items = (await client.get("/api/v1/drivers")).json()["items"]

    assert [item["driver_id"] for item in items] == [shown["driver_id"]]
    assert hidden["driver_id"] not in {item["driver_id"] for item in items}


async def test_a_new_driver_waits_to_be_published(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """Entering a person and publishing them are two actions, unlike entering a bus.

    A bus is presentable the moment it is typed in; a person is not — the portrait and the
    years behind the wheel do not exist yet, while the phone number already does. Which is
    why this default is off.
    """
    response = await client.post(
        "/api/v1/admin/drivers",
        json={
            "definition": {
                "last_name": "Новенький",
                "first_name": "Пётр",
                "middle_name": "",
                "phone": "+79994445566",
                "photo": None,
            },
        },
        headers=admin_headers,
    )
    response.raise_for_status()

    assert response.json()["is_public"] is False
    assert response.json()["driver_id"] not in {
        item["driver_id"] for item in (await client.get("/api/v1/drivers")).json()["items"]
    }


async def test_a_driver_kept_off_the_team_page_still_meets_their_passengers(
    client: AsyncClient,
    admin_headers: dict[str, str],
    make_trip: TripFactory,
) -> None:
    """`is_public` is about the About page, not about who meets the passenger at the stop."""
    driver = await _create(
        client, admin_headers, _definition(is_public=False, photo="/api/v1/media/face.jpg")
    )
    trip = await make_trip(driver_id=driver["driver_id"])

    offer = (await client.get(f"/api/v1/trips/{trip['trip_id']}")).json()

    assert offer["driver"]["full_name"] == "Иванов Иван Иванович"
    assert offer["driver"]["photo"] == "/api/v1/media/face.jpg"
    shown = (await client.get("/api/v1/drivers")).json()["items"]
    assert shown == [], "and the team page on the site does not show them"


async def test_the_team_page_needs_no_password(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """The showcase is public where the registry is not: a visitor to the site is what reads it."""
    await _create(client, admin_headers)

    assert (await client.get("/api/v1/drivers")).status_code == 200
    assert (await client.get("/api/v1/admin/drivers")).status_code == 401
