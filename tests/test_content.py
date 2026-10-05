"""Editable site content: public read, dispatcher replacement, and its guard rails."""

import asyncio
from typing import Any

from httpx import AsyncClient

CONTENT_PATH = "/api/v1/content"
ADMIN_CONTENT_PATH = "/api/v1/admin/content"


def content_payload(**overrides: Any) -> dict:
    """Return a minimal valid document, with fields overridden per test."""
    document = {
        "intro": {
            "kicker": "О компании",
            "title": "Возим по Крыму",
            "lead": "Междугородние и пригородные перевозки.",
            "highlights": [{"icon": "shield", "title": "Лицензия", "text": "Госавтодорнадзор"}],
        },
        "contacts": [{"icon": "phone", "label": "Телефон", "value": "+7 000", "href": "tel:+7000"}],
        "documents": [
            {
                "id": "licence",
                "title": "Лицензия",
                "description": "Выписка из реестра.",
                "file": "/documents/licence.pdf",
            },
        ],
        "legal_entity": "ИП Иванов",
    }
    document.update(overrides)
    return document


async def save(client: AsyncClient, headers: dict[str, str], *, version: int = 0, **overrides: Any) -> Any:
    """Save a document and return the raw response."""
    return await client.put(
        ADMIN_CONTENT_PATH,
        json={"expected_version": version, "content": content_payload(**overrides)},
        headers=headers,
    )


async def test_content_is_empty_until_it_is_saved(client: AsyncClient) -> None:
    """An empty database answers None, so the frontend shows the copy it ships with instead of failing."""
    response = await client.get(CONTENT_PATH)

    assert response.status_code == 200
    assert response.json() == {"content": None, "version": 0}


async def test_saved_content_is_returned_publicly(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    saved = await save(client, admin_headers)
    assert saved.status_code == 200
    assert saved.json()["version"] == 1

    response = await client.get(CONTENT_PATH)

    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert body["content"]["intro"]["title"] == "Возим по Крыму"
    assert body["content"]["legal_entity"] == "ИП Иванов"


async def test_the_fleet_is_not_part_of_the_text(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """Vehicles live in the registry: page copy must not hold a second version of them."""
    body = content_payload()
    body["vehicles"] = [
        {"id": "sprinter", "name": "Sprinter", "description": "x", "seats": 20, "photo": None}
    ]

    response = await client.put(
        "/api/v1/admin/content",
        json={"expected_version": 0, "content": body},
        headers=admin_headers,
    )

    assert response.status_code == 422


async def test_second_save_bumps_the_version(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    assert (await save(client, admin_headers, version=0)).status_code == 200

    second = await save(client, admin_headers, version=1, legal_entity="ИП Петров")

    assert second.status_code == 200
    assert second.json()["version"] == 2
    assert (await client.get(CONTENT_PATH)).json()["content"]["legal_entity"] == "ИП Петров"


async def test_stale_version_is_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """A second tab must not overwrite what the first one saved."""
    await save(client, admin_headers, version=0)

    conflict = await save(client, admin_headers, version=0, legal_entity="ИП Петров")

    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "CONTENT_VERSION_CONFLICT"
    assert (await client.get(CONTENT_PATH)).json()["content"]["legal_entity"] == "ИП Иванов"


async def test_executable_links_are_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """The link goes straight into an href, so `javascript:` would be stored XSS."""
    response = await save(
        client,
        admin_headers,
        contacts=[{"icon": "phone", "label": "Телефон", "value": "+7 000", "href": "javascript:alert(1)"}],
    )

    assert response.status_code == 422
    assert (await client.get(CONTENT_PATH)).json()["content"] is None


async def test_duplicate_list_keys_are_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    response = await save(
        client,
        admin_headers,
        documents=[
            {"id": "same", "title": "Лицензия", "description": "Выписка.", "file": "/documents/a.pdf"},
            {"id": "same", "title": "Устав", "description": "Копия.", "file": "/documents/b.pdf"},
        ],
    )

    assert response.status_code == 422


async def test_home_page_hero_is_editable(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """The home page hero is edited from the same place the About page is."""
    hero = {
        "eyebrow": "Билеты онлайн",
        "title": "Крым —",
        "title_accent": "за пару минут",
        "lead": "Выберите рейс и получите ссылку на оплату.",
        "highlights": [{"icon": "ticket", "title": "Быстро", "text": "Бронь за пару минут"}],
    }

    saved = await save(client, admin_headers, hero=hero)

    assert saved.status_code == 200
    assert (await client.get(CONTENT_PATH)).json()["content"]["hero"] == hero


async def test_document_saved_before_the_hero_existed_keeps_working(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """A document saved without `hero` stays valid: otherwise the whole page would fall back to defaults."""
    saved = await save(client, admin_headers)
    assert saved.status_code == 200

    hero = (await client.get(CONTENT_PATH)).json()["content"]["hero"]

    assert hero["title"] == "Между городами —"
    assert hero["title_accent"] == "без лишних шагов"
    assert [point["title"] for point in hero["highlights"]] == ["Без пароля", "Быстро"]


async def test_unknown_icon_is_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    response = await save(
        client,
        admin_headers,
        contacts=[{"icon": "rocket", "label": "Телефон", "value": "+7 000"}],
    )

    assert response.status_code == 422


async def test_editing_content_requires_dispatcher(client: AsyncClient) -> None:
    anonymous = await client.put(
        ADMIN_CONTENT_PATH,
        json={"expected_version": 0, "content": content_payload()},
    )
    assert anonymous.status_code == 401

    wrong_password = await client.put(
        ADMIN_CONTENT_PATH,
        json={"expected_version": 0, "content": content_payload()},
        headers={"Authorization": "Bearer nope"},
    )
    assert wrong_password.status_code == 403

    assert (await client.get(CONTENT_PATH)).status_code == 200


async def test_content_edits_are_audited(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    await save(client, admin_headers, version=0)
    await save(client, admin_headers, version=1, legal_entity="ИП Петров")

    audit = await client.get("/api/v1/admin/audit", headers=admin_headers)

    assert audit.status_code == 200
    entries = [entry for entry in audit.json()["items"] if entry["action"] == "content_updated"]
    assert len(entries) == 2
    newest = entries[0]
    assert newest["target_type"] == "content"
    assert newest["target_id"] == "site"
    assert newest["before"]["legal_entity"] == "ИП Иванов"
    assert newest["after"]["legal_entity"] == "ИП Петров"


async def test_saving_the_first_version_from_two_tabs_is_a_conflict_not_an_outage(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """The lock taken while reading holds nothing when there is no row to hold.

    So two first saves both see no block, both believe the version is zero, and both insert.
    The loser used to collide with the unique key on `block_key` — an answer about the
    database, on a database that is perfectly fine. What is true is what it is told now:
    while it was writing, the version stopped being zero.
    """
    first, second = await asyncio.gather(
        save(client, admin_headers, legal_entity="ИП Первый"),
        save(client, admin_headers, legal_entity="ИП Второй"),
    )

    outcomes = sorted(response.status_code for response in (first, second))
    assert outcomes == [200, 409], [first.json(), second.json()]
    [refused] = [response for response in (first, second) if response.status_code == 409]
    assert refused.json()["error"]["code"] == "CONTENT_VERSION_CONFLICT"
