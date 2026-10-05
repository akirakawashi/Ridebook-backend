"""Alembic migration invariants exercised against the temporary PostgreSQL."""

from dataclasses import dataclass

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

import backend.infrastructure.database.tables  # noqa: F401 — importing the package registers every table on the metadata
from backend.infrastructure.database.base import BaseModel
from tests.conftest import alembic_config


@dataclass(frozen=True, slots=True)
class IndexShape:
    """What a query needs from an index: over which columns, in which order, by which method.

    Spelled the way Postgres renders one key column at a time — `created_at DESC`,
    `name_key gin_trgm_ops` — so an expectation reads like the `CREATE INDEX` it stands for
    and is compared whole, not searched for inside a larger string.
    """

    columns: tuple[str, ...]
    unique: bool = False
    method: str = "btree"


#: Indexes the queries actually rely on, and the shape each one has to have.
#:
#: Named one by one rather than counted: an index nobody reads costs writes forever and
#: nothing ever notices, and an index over the wrong expression looks present while being
#: unusable — the exact failure this list is here to catch.
EXPECTED_INDEXES = {
    # Every name is stored twice — as entered and as the comparison key — so uniqueness,
    # search and ordering all read one plain column instead of a SQL expression.
    "uq_cities_name_key": IndexShape(("name_key",), unique=True),
    "uq_stops_city_name_key": IndexShape(("city_id", "name_key"), unique=True),
    "uq_routes_name_key": IndexShape(("name_key",), unique=True),
    "ix_cities_name_key_trgm": IndexShape(("name_key gin_trgm_ops",), method="gin"),
    "ix_stops_name_key_trgm": IndexShape(("name_key gin_trgm_ops",), method="gin"),
    # Working lists: live rows first, ordered by the same key the query sorts on.
    "ix_routes_archived_name_key": IndexShape(("is_archived", "name_key")),
    "ix_vehicles_archived_name_key": IndexShape(("is_archived", "name_key")),
    "uq_vehicles_plate_key": IndexShape(("plate_key",), unique=True),
    "ix_drivers_archived_name_key": IndexShape(("is_archived", "name_key")),
    "uq_drivers_phone_key": IndexShape(("phone_key",), unique=True),
    "ix_trips_route_id": IndexShape(("route_id",)),
    # Combined by the planner for «is this bus or this person already out», asked on every save.
    "ix_trips_vehicle_id": IndexShape(("vehicle_id",)),
    "ix_trips_driver_id": IndexShape(("driver_id",)),
    # "What stands on this dictionary entry" is the question deletion and renaming both ask.
    "ix_trip_stops_city_id": IndexShape(("city_id",)),
    "ix_trip_stops_stop_id": IndexShape(("stop_id",)),
    "ix_route_stops_city_id": IndexShape(("city_id",)),
    "ix_route_stops_stop_id": IndexShape(("stop_id",)),
    # Dispatcher substring search over trip stops and bookings.
    "ix_trip_stops_name_trgm": IndexShape(("name gin_trgm_ops",), method="gin"),
    "ix_customers_name_key_trgm": IndexShape(("name_key gin_trgm_ops",), method="gin"),
    "ix_customers_phone_key_trgm": IndexShape(("phone_key gin_trgm_ops",), method="gin"),
    "ix_bookings_origin_name_trgm": IndexShape(("origin_name gin_trgm_ops",), method="gin"),
    "ix_bookings_destination_name_trgm": IndexShape(("destination_name gin_trgm_ops",), method="gin"),
    # Keyset pagination and the feed's own access paths. The id closing each list is the one
    # its query breaks ties on: without it the page boundary needs a sort the index could
    # have supplied, and two rows of the same second can trade places between pages.
    "ix_trip_stops_position_departure": IndexShape(("position", "departure_at", "trip_id")),
    "ix_bookings_created_id": IndexShape(("created_at DESC", "booking_id")),
    "ix_bookings_status_created_id": IndexShape(("status", "created_at DESC", "booking_id")),
    "ix_bookings_payment_created_id": IndexShape(("payment_status", "created_at DESC", "booking_id")),
    "ix_bookings_departure_at": IndexShape(("departure_at",)),
    "ix_bookings_trip_interval": IndexShape(("trip_id", "from_position", "to_position")),
    "ix_bookings_customer_departure": IndexShape(("customer_id", "departure_at")),
    "ix_media_created_id": IndexShape(("created_at DESC", "media_id")),
    # The log is read as a whole feed and as the history of one object; both carry the id
    # the query breaks ties on, so neither has to sort what the index already ordered.
    "ix_audit_log_created_id": IndexShape(("created_at DESC", "audit_log_id DESC")),
    "ix_audit_log_target_created": IndexShape(("target_id", "created_at DESC", "audit_log_id DESC")),
}

#: Indexes deliberately removed, listed so they cannot creep back in unnoticed.
#:
#: The last four were dropped after checking, on a seeded copy, that removing them changed
#: no plan: a two-valued status the planner never picks, a prefix of the interval index
#: beside it, and two foreign keys nothing ever queries by.
RETIRED_INDEXES = (
    "ix_trips_status",
    "ix_bookings_trip_status",
    "ix_routes_vehicle_id",
    "ix_routes_driver_id",
    "ix_audit_log_created_at",
    # The feed matches cities through the dictionary now; nothing looks up a trip stop by
    # its own name any more, except by substring, which only the trigram index can serve.
    "ix_trip_stops_name_departure",
    "ix_trip_stops_lower_name_departure",
    # Over the raw column, so unusable by any query — all of them fold the name first.
    "ix_cities_name_trgm",
    "ix_stops_name_trgm",
    "ix_vehicles_archived_name",
    "ix_routes_archived",
    # Expression indexes replaced by a stored comparison key: Alembic cannot compare an
    # index built on an expression, so a change to one would never have been detected.
    "uq_cities_normalized_name",
    "uq_stops_city_normalized_name",
    "uq_routes_normalized_name",
    "ix_cities_normalized_name_trgm",
    "ix_stops_normalized_name_trgm",
    # Bookings stopped expiring: a booking made with a confirmed phone holds its seats until
    # somebody cancels it, so there is no deadline left to index, alone or beside the status.
    "ix_bookings_expires_at",
    "ix_bookings_status_expires",
    # Duplicated the unique constraint over exactly the same two columns.
    "ix_route_stops_route_position",
    # The passenger's page stopped asking "what did I buy last" and started asking "what am
    # I about to take", so the order it needs is by departure, not by purchase.
    "ix_bookings_customer_created",
)


#: Every index of the current schema, one key column per rendered string.
#:
#: Read from the catalogue rather than from `pg_indexes.indexdef`, whose text opens with the
#: index's own name: a substring search over it answers "a column by that name is mentioned
#: somewhere", and for `ix_trips_driver_id` the only mention is the name itself.
_INDEX_SHAPES = text(
    """
    SELECT index_class.relname AS name,
           index_meta.indisunique AS is_unique,
           access_method.amname AS method,
           array(
               SELECT pg_get_indexdef(index_meta.indexrelid, key, true)
                      || CASE WHEN operator_class.opcdefault THEN '' ELSE ' ' || operator_class.opcname END
                      || CASE WHEN index_meta.indoption[key - 1] & 1 = 1 THEN ' DESC' ELSE '' END
               FROM generate_series(1, index_meta.indnkeyatts) AS key
               JOIN pg_opclass AS operator_class ON operator_class.oid = index_meta.indclass[key - 1]
               ORDER BY key
           ) AS columns
    FROM pg_index AS index_meta
    JOIN pg_class AS index_class ON index_class.oid = index_meta.indexrelid
    JOIN pg_namespace AS schema ON schema.oid = index_class.relnamespace
    JOIN pg_am AS access_method ON access_method.oid = index_class.relam
    WHERE schema.nspname = current_schema()
    """,
)


async def _index_shapes(db_engine: AsyncEngine) -> dict[str, IndexShape]:
    async with db_engine.connect() as connection:
        rows = (await connection.execute(_INDEX_SHAPES)).all()
    return {
        row.name: IndexShape(
            # Postgres quotes reserved words in the rendering, and `position` is one of them.
            columns=tuple(column.replace('"', "") for column in row.columns),
            unique=row.is_unique,
            method=row.method,
        )
        for row in rows
    }


async def test_schema_is_at_the_single_head_revision(db_engine: AsyncEngine) -> None:
    async with db_engine.connect() as connection:
        revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))

    script = ScriptDirectory.from_config(alembic_config())
    assert revision == script.get_current_head()
    assert len(script.get_heads()) == 1, "a branch in the history: two heads cannot be applied at once"


async def test_trigram_extension_is_ensured_by_the_migration_run(db_engine: AsyncEngine) -> None:
    """`CREATE EXTENSION` is never autogenerated: env.py installs it, or the schema cannot build."""
    async with db_engine.connect() as connection:
        exists = await connection.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')"),
        )

    assert exists is True


async def test_stop_schedule_constraint_is_enforced_by_the_database(db_engine: AsyncEngine) -> None:
    """A stop with neither time must not exist, even for someone going around the application."""
    async with db_engine.connect() as connection:
        exists = await connection.scalar(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM pg_constraint
                    WHERE conrelid = 'trip_stop'::regclass
                      AND conname = 'ck_trip_stops_has_schedule_time'
                )
                """,
            ),
        )

    assert exists is True


@pytest.mark.parametrize(("index_name", "expected"), EXPECTED_INDEXES.items())
async def test_index_exists_with_the_shape_its_query_needs(
    db_engine: AsyncEngine,
    index_name: str,
    expected: IndexShape,
) -> None:
    shapes = await _index_shapes(db_engine)

    assert index_name in shapes, f"index {index_name} is gone from the schema"
    assert shapes[index_name] == expected, f"{index_name}: built differently from the way the query reads it"


async def test_retired_indexes_are_gone(db_engine: AsyncEngine) -> None:
    shapes = await _index_shapes(db_engine)

    assert [name for name in RETIRED_INDEXES if name in shapes] == []


async def test_the_migrated_schema_is_what_the_models_declare(db_engine: AsyncEngine) -> None:
    """Nothing else compares the two, and the initial migration is edited by hand.

    Every other test drives the app, which sends whatever the models say — so a column the
    migration left nullable, or a type it got wrong, would stay invisible until production
    accepted a row the code believes impossible. This asks Alembic the question directly.
    """
    async with db_engine.connect() as connection:
        difference = await connection.run_sync(
            lambda sync_connection: compare_metadata(
                MigrationContext.configure(sync_connection),
                BaseModel.metadata,
            ),
        )

    assert difference == [], "\n".join(str(item) for item in difference)


@pytest.mark.parametrize("column", ["vehicle_id", "driver_id"])
async def test_a_run_cannot_exist_without_its_bus_and_driver(db_engine: AsyncEngine, column: str) -> None:
    """The rule is the database's, not only the API's — a trip has both or it does not exist.

    `RESTRICT` is the other half: a bus or a person some run still points at cannot be
    deleted out from under it, and retiring them is the supported way out.
    """
    async with db_engine.connect() as connection:
        nullable = await connection.scalar(
            text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = 'trip' AND column_name = :column",
            ),
            {"column": column},
        )
        on_delete = await connection.scalar(
            text(
                "SELECT confdeltype FROM pg_constraint "
                "WHERE conrelid = 'trip'::regclass AND contype = 'f' "
                "  AND conkey = ARRAY[(SELECT attnum FROM pg_attribute "
                "                      WHERE attrelid = 'trip'::regclass AND attname = :column)]::smallint[]",
            ),
            {"column": column},
        )

    assert nullable == "NO"
    assert on_delete == b"r", "ondelete must be RESTRICT; Alembic never compares it, so only this test does"
