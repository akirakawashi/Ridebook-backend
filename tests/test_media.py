"""Uploaded photos and documents: storage in MinIO, delivery, and guard rails."""

import asyncio
import threading
import zlib
from typing import Any, cast
from urllib.parse import unquote
from uuid import UUID

import pytest
from httpx import AsyncClient
from minio import Minio as S3SdkClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from urllib3 import HTTPConnectionPool
from urllib3.exceptions import MaxRetryError

from backend.application.errors import MediaStorageUnavailableError
from backend.infrastructure.database.engine import create_session_maker
from backend.infrastructure.database.repositories import MediaRepository
from backend.infrastructure.s3.clients import ensure_bucket
from backend.infrastructure.s3.object_storage import S3ObjectStorage
from tests.conftest import MEDIA_MAX_UPLOAD_BYTES, wait_until_blocked

ADMIN_MEDIA_PATH = "/api/v1/admin/media"


def png_bytes() -> bytes:
    """Return a real 1x1 PNG, so type detection sees a genuine signature."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            len(payload).to_bytes(4, "big") + kind + payload + zlib.crc32(kind + payload).to_bytes(4, "big")
        )

    header = (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    pixel = zlib.compress(b"\x00\xff\xff\xff")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixel) + chunk(b"IEND", b"")


PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF" + (32).to_bytes(4, "little") + b"WEBPVP8 " + b"\x00" * 24
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


async def upload(client: AsyncClient, headers: dict[str, str], *, name: str, payload: bytes) -> Any:
    """Upload one file and return the raw response."""
    return await client.post(
        ADMIN_MEDIA_PATH, files={"file": (name, payload, "application/octet-stream")}, headers=headers
    )


async def test_image_is_stored_and_served(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    payload = png_bytes()

    created = await upload(client, admin_headers, name="bus.png", payload=payload)

    assert created.status_code == 200
    record = created.json()
    assert record["media_type"] == "image/png"
    assert record["kind"] == "image"
    assert record["size_bytes"] == len(payload)
    assert record["url"] == f"/api/v1/media/{record['media_id']}"

    served = await client.get(record["url"])
    assert served.status_code == 200
    assert served.content == payload
    assert served.headers["content-type"] == "image/png"
    assert "immutable" in served.headers["cache-control"]


async def test_document_is_stored_as_document(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    created = await upload(client, admin_headers, name="licence.pdf", payload=PDF)

    assert created.status_code == 200
    assert created.json()["kind"] == "document"
    assert created.json()["media_type"] == "application/pdf"


async def test_every_allowed_type_is_accepted(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    for name, payload, expected in (
        ("photo.jpg", JPEG, "image/jpeg"),
        ("photo.webp", WEBP, "image/webp"),
        ("photo.png", png_bytes(), "image/png"),
        ("doc.pdf", PDF, "application/pdf"),
    ):
        response = await upload(client, admin_headers, name=name, payload=payload)
        assert response.status_code == 200, name
        assert response.json()["media_type"] == expected


async def test_type_is_decided_by_bytes_not_by_name(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """An SVG can execute scripts; renamed to .png it still has to be refused."""
    response = await upload(client, admin_headers, name="innocent.png", payload=SVG)

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "MEDIA_UNSUPPORTED_TYPE"

    listing = await client.get(ADMIN_MEDIA_PATH, headers=admin_headers)
    assert listing.json()["items"] == []


async def test_oversized_upload_is_refused(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    response = await upload(
        client,
        admin_headers,
        name="huge.png",
        payload=png_bytes() + b"\x00" * MEDIA_MAX_UPLOAD_BYTES,
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "MEDIA_TOO_LARGE"


async def test_file_name_is_only_a_label(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    """The file name comes from the client, so a path inside it must never reach storage."""
    created = await upload(client, admin_headers, name="../../etc/passwd.png", payload=png_bytes())

    assert created.status_code == 200
    assert "/" not in created.json()["file_name"]
    assert created.json()["file_name"] == "passwd.png"


async def test_files_are_listed_newest_first(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    await upload(client, admin_headers, name="first.png", payload=png_bytes())
    await upload(client, admin_headers, name="second.pdf", payload=PDF)

    listing = await client.get(ADMIN_MEDIA_PATH, headers=admin_headers)

    assert listing.status_code == 200
    assert [item["file_name"] for item in listing.json()["items"]] == ["second.pdf", "first.png"]


async def test_deleted_file_stops_being_served(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    record = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()

    deleted = await client.delete(f"{ADMIN_MEDIA_PATH}/{record['media_id']}", headers=admin_headers)

    assert deleted.status_code == 204
    assert (await client.get(record["url"])).status_code == 404
    assert (await client.get(ADMIN_MEDIA_PATH, headers=admin_headers)).json()["items"] == []


async def test_file_used_by_content_cannot_be_deleted(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    record = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()
    content = {
        "intro": {"kicker": "О компании", "title": "Возим", "lead": "Описание.", "highlights": []},
        "contacts": [],
        "documents": [
            {"id": "licence", "title": "Лицензия", "description": "Выписка.", "file": record["url"]},
        ],
        "legal_entity": "ИП Иванов",
    }
    saved = await client.put(
        "/api/v1/admin/content",
        json={"expected_version": 0, "content": content},
        headers=admin_headers,
    )
    assert saved.status_code == 200

    refused = await client.delete(f"{ADMIN_MEDIA_PATH}/{record['media_id']}", headers=admin_headers)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "MEDIA_IN_USE"
    assert (await client.get(record["url"])).status_code == 200


async def test_file_used_by_a_vehicle_cannot_be_deleted(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """A vehicle photo lives in the registry rather than in page copy, and the guard must reach there too."""
    record = (await upload(client, admin_headers, name="viano.png", payload=png_bytes())).json()
    created = await client.post(
        "/api/v1/admin/vehicles",
        json={
            "definition": {
                "name": "Mercedes-Benz Viano",
                "description": "Белый",
                "plate": "х333хх82",
                "seats": 8,
                "photos": [record["url"]],
                "is_public": True,
            },
        },
        headers=admin_headers,
    )
    assert created.status_code == 200

    refused = await client.delete(f"{ADMIN_MEDIA_PATH}/{record['media_id']}", headers=admin_headers)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "MEDIA_IN_USE"


async def test_a_file_is_deleted_only_while_nobody_is_starting_to_use_it(
    client: AsyncClient,
    admin_headers: dict[str, str],
    db_engine: AsyncEngine,
) -> None:
    """The three «is anything still using this» reads go to tables the media row cannot lock.

    Saving a vehicle does not take that row and has no reason to: the dispatcher picking a
    photo in the form and the dispatcher deleting it from the library meet on different
    tables. A lock is worth something only if both sides take it — one side alone protects
    nothing — so both are made to wait here, in turn.
    """
    record = (await upload(client, admin_headers, name="sprinter.png", payload=png_bytes())).json()

    def save_vehicle() -> Any:
        return client.post(
            "/api/v1/admin/vehicles",
            json={
                "definition": {
                    "name": "Mercedes-Benz Sprinter",
                    "description": "Серый",
                    "plate": "х777хх82",
                    "seats": 19,
                    "photos": [record["url"]],
                    "is_public": True,
                },
            },
            headers=admin_headers,
        )

    async with AsyncSession(db_engine) as deleting:
        await MediaRepository.lock_references(deleting)
        saving = asyncio.ensure_future(save_vehicle())
        await wait_until_blocked(deleting)

    assert (await saving).status_code == 200

    async with AsyncSession(db_engine) as saving_side:
        await MediaRepository.lock_references(saving_side)
        removal = asyncio.ensure_future(
            client.delete(f"{ADMIN_MEDIA_PATH}/{record['media_id']}", headers=admin_headers),
        )
        await wait_until_blocked(saving_side)

    # Having waited its turn, the deletion sees the reference that was written meanwhile,
    # and that answer is what it waited for: without the lock this was a 204 and a card
    # pointing at a file that is gone.
    assert (await removal).status_code == 409


async def test_file_used_by_a_driver_cannot_be_deleted(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """A driver portrait is the third place files live, and the guard has to reach that one as well."""
    record = (await upload(client, admin_headers, name="ivanov.png", payload=png_bytes())).json()
    created = await client.post(
        "/api/v1/admin/drivers",
        json={
            "definition": {
                "last_name": "Иванов",
                "first_name": "Иван",
                "middle_name": "Иванович",
                "phone": "+7 999 123-45-67",
                "photo": record["url"],
                "is_public": True,
            },
        },
        headers=admin_headers,
    )
    assert created.status_code == 200

    refused = await client.delete(f"{ADMIN_MEDIA_PATH}/{record['media_id']}", headers=admin_headers)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "MEDIA_IN_USE"


async def test_unknown_file_is_not_found(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    unknown = "00000000-0000-0000-0000-000000000000"

    assert (await client.get(f"/api/v1/media/{unknown}")).status_code == 404
    assert (await client.delete(f"{ADMIN_MEDIA_PATH}/{unknown}", headers=admin_headers)).status_code == 404


async def test_uploading_requires_dispatcher_but_reading_does_not(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    anonymous = await client.post(ADMIN_MEDIA_PATH, files={"file": ("bus.png", png_bytes(), "image/png")})
    assert anonymous.status_code == 401
    assert (await client.get(ADMIN_MEDIA_PATH)).status_code == 401

    record = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()
    assert (await client.get(record["url"])).status_code == 200


async def test_uploads_and_deletions_are_audited(client: AsyncClient, admin_headers: dict[str, str]) -> None:
    record = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()
    await client.delete(f"{ADMIN_MEDIA_PATH}/{record['media_id']}", headers=admin_headers)

    audit = await client.get("/api/v1/admin/audit", headers=admin_headers)

    entries = audit.json()["items"]
    assert [entry["action"] for entry in entries][:2] == ["media_deleted", "media_uploaded"]
    assert entries[0]["target_type"] == "media"
    assert entries[0]["before"]["file_name"] == "bus.png"


async def test_the_bucket_check_never_runs_on_the_event_loop() -> None:
    """Asking whether the bucket exists is a blocking call, and one loop serves every request.

    The MinIO SDK builds its pool with five retries and a five-minute timeout, so unreachable
    storage answers in seconds at best. Run on the loop, that is not one slow request — it is
    every request, including the searches and the bookings, waiting behind a photo.
    """
    called_on: list[int] = []

    class RecordingClient:
        def bucket_exists(self, bucket: str) -> bool:
            called_on.append(threading.get_ident())
            assert bucket == "media"
            return True

    await ensure_bucket(cast("S3SdkClient", RecordingClient()), "media")

    assert called_on, "the bucket still has to be checked"
    assert threading.get_ident() not in called_on, "just not here"


async def test_the_file_is_removed_only_after_the_row_is_gone_for_good(
    client: AsyncClient,
    admin_headers: dict[str, str],
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Of the two ways a delete can end half-done, only one of them can be undone.

    An object left in storage with no row is invisible rubbish. A row left pointing at an
    object that is gone is a picker line, a vehicle card and a page showing a broken image,
    and nothing puts a file back. So the object goes last — after the row is not merely
    deleted but committed, which is what another connection no longer seeing it means.
    """
    uploaded = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()
    media_id = UUID(uploaded["media_id"])
    session_maker = create_session_maker(db_engine)
    row_gone_by_then: list[bool] = []
    remove_object = S3ObjectStorage.delete

    async def watch_then_remove(storage: S3ObjectStorage, key: str) -> None:
        async with session_maker() as onlooker:
            row_gone_by_then.append(await MediaRepository.get(onlooker, media_id) is None)
        await remove_object(storage, key)

    monkeypatch.setattr(S3ObjectStorage, "delete", watch_then_remove)
    deleted = await client.delete(f"{ADMIN_MEDIA_PATH}/{media_id}", headers=admin_headers)

    assert deleted.status_code == 204
    assert row_gone_by_then == [True], "the file was taken away while the row could still come back"


async def test_a_storage_that_refuses_does_not_un_delete_the_file(
    client: AsyncClient,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past the commit there is nothing left to refuse: the entry is gone, the object is litter."""
    uploaded = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise MediaStorageUnavailableError

    monkeypatch.setattr(S3ObjectStorage, "delete", refuse)
    deleted = await client.delete(f"{ADMIN_MEDIA_PATH}/{uploaded['media_id']}", headers=admin_headers)
    monkeypatch.undo()

    assert deleted.status_code == 204
    assert (await client.get(ADMIN_MEDIA_PATH, headers=admin_headers)).json()["items"] == []


async def test_a_saved_file_keeps_the_name_it_was_uploaded_under(
    client: AsyncClient,
    admin_headers: dict[str, str],
) -> None:
    """«Лицензия.pdf», not the UUID out of the address bar.

    The name travelled from the database through the service and was thrown away at the last
    step: the response said `Content-Disposition: inline` and nothing else, so a document
    saved from the page landed on disk named after the id it was fetched by. `filename*` is
    the encoded form, because these names are Russian and the plain one is ASCII only.
    """
    uploaded = (await upload(client, admin_headers, name="Лицензия.pdf", payload=PDF)).json()

    served = await client.get(f"/api/v1/media/{uploaded['media_id']}")

    assert served.status_code == 200
    disposition = served.headers["content-disposition"]
    assert disposition.startswith("inline; filename*=UTF-8''")
    assert unquote(disposition.split("UTF-8''")[1]) == "Лицензия.pdf"


async def test_unreachable_storage_is_answered_as_unavailable_not_as_a_crash(
    client: AsyncClient,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one case MediaStorageUnavailableError exists for was the one case it did not cover.

    The adapter caught `S3Error`, which MinIO raises when it *answered* — that is, when it is
    up. Storage nobody can reach never gets that far: the SDK's pool gives up after five
    retries with a `urllib3` error, six seconds later, and that is neither an `S3Error` nor a
    builtin `ConnectionError`. Nothing downstream recognised it, so the schema promised
    `503 MEDIA_STORAGE_UNAVAILABLE` on all three media endpoints while a stopped MinIO
    produced a bare 500.

    Raised here rather than waited for: the exception is the one a dead endpoint really
    produces, checked by hand against the SDK, and the six seconds are not worth a suite.
    """
    uploaded = (await upload(client, admin_headers, name="bus.png", payload=png_bytes())).json()

    def unreachable(*_args: object, **_kwargs: object) -> bytes:
        raise MaxRetryError(HTTPConnectionPool(host="127.0.0.1", port=1), "/ridebook-media")

    monkeypatch.setattr(S3ObjectStorage, "_read", unreachable)
    served = await client.get(f"/api/v1/media/{uploaded['media_id']}")

    assert served.status_code == 503
    assert served.json()["error"]["code"] == "MEDIA_STORAGE_UNAVAILABLE"
