"""Use-case service for filling the city and stop dictionary."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.audit.recorder import record as record_audit
from backend.application.dictionary.models import (
    CityListResultDTO,
    CityRecordDTO,
    CityStopsResultDTO,
    StopRecordDTO,
)
from backend.application.errors import (
    CityNotFoundError,
    DictionaryEntryExistsError,
    DictionaryEntryInUseError,
    StopNotFoundError,
)
from backend.application.trips.naming import compose_stop_name
from backend.application.types.enums import AuditAction, AuditTargetType
from backend.infrastructure.database.repositories import CitySummaryDTO, DictionaryRepository, EntryUsageDTO
from backend.infrastructure.database.tables import City, Stop


class DictionaryService:
    """Read, extend and correct the dictionary trip stops are built from.

    Renaming and deleting are corrections, not moves. A trip holds its city and stop by
    id, so a rename reaches every run that stands on the entry — including what passengers
    search by — and only the stored label has to be rebuilt behind it. Deleting is limited
    to entries nothing stands on, which is also what ``ON DELETE RESTRICT`` enforces
    underneath: a typo is cleared away, a place that carried passengers is not.

    Merging two entries into one is deliberately absent. It is what a typo noticed late
    needs, and it cannot be done blindly: a merge can leave one trip calling at the same
    stop twice, which trip validation forbids outright.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Store the request-scoped database session."""
        self._session = session

    async def list_cities(
        self,
        *,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> CityListResultDTO:
        """Return one alphabetical page of cities with their stop counts."""
        rows, total = await DictionaryRepository.list_cities(
            self._session,
            query=query,
            limit=limit,
            offset=offset,
        )
        return CityListResultDTO(
            items=tuple(
                CityRecordDTO(
                    city_id=row.city_id, name=row.name, stop_count=row.stop_count, in_use=row.in_use
                )
                for row in rows
            ),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def add_city(self, *, name: str) -> CityRecordDTO:
        """Add one city, refusing a name the dictionary already holds."""
        city = await DictionaryRepository.create_city(self._session, name=name)
        if city is None:
            raise DictionaryEntryExistsError(message=f"город «{name.strip()}» уже есть в справочнике")
        return CityRecordDTO(city_id=city.city_id, name=city.name, stop_count=0, in_use=False)

    async def list_stops(self, city_id: UUID) -> CityStopsResultDTO:
        """Return one city together with every stop that belongs to it."""
        city = await self._require_city(city_id)
        stops = await DictionaryRepository.list_stops_of_city(self._session, city_id)
        summary = await DictionaryRepository.city_summary(self._session, city_id)
        return CityStopsResultDTO(
            city=self._city_record(city, summary),
            items=tuple(
                StopRecordDTO(stop_id=stop.stop_id, city_id=stop.city_id, name=stop.name, in_use=stop.in_use)
                for stop in stops
            ),
        )

    async def add_stop(self, city_id: UUID, *, name: str) -> StopRecordDTO:
        """Add one stop to a city, refusing a name that city already holds."""
        city = await self._require_city(city_id)
        stop = await DictionaryRepository.create_stop(self._session, city_id=city.city_id, name=name)
        if stop is None:
            raise DictionaryEntryExistsError(
                message=f"остановка «{name.strip()}» уже есть в городе «{city.name}»",
            )
        return StopRecordDTO(stop_id=stop.stop_id, city_id=stop.city_id, name=stop.name, in_use=False)

    async def rename_city(self, city_id: UUID, *, name: str) -> CityRecordDTO:
        """Rename one city everywhere at once.

        Every trip and route keeps its `city_id`, so the new name reaches all of them —
        including the feed, which resolves what a passenger typed against the dictionary
        rather than against the stored label. The labels themselves are a cache of exactly
        this, so they are rebuilt right after.
        """
        city = await self._require_city(city_id)
        # Renaming changes neither the stop count nor whether anything stands on the city, so
        # the before and after snapshots differ by the name alone and are counted once.
        summary = await DictionaryRepository.city_summary(self._session, city_id)
        before = self._city_record(city, summary)
        previous_name = city.name
        if await DictionaryRepository.rename_city(self._session, city, name=name) is None:
            raise DictionaryEntryExistsError(message=f"город «{name.strip()}» уже есть в справочнике")
        await self._carry_own_point(city, previous_name)
        await self._relabel_city(city_id)
        after = self._city_record(city, summary)
        await record_audit(
            self._session,
            action=AuditAction.DICTIONARY_UPDATED,
            target_type=AuditTargetType.DICTIONARY,
            target_id=city.city_id,
            before=before,
            after=after,
        )
        return after

    async def rename_stop(self, city_id: UUID, stop_id: UUID, *, name: str) -> StopRecordDTO:
        """Rename one stop inside its city, rebuilding the labels that quote it."""
        city = await self._require_city(city_id)
        stop = await self._require_stop(city_id, stop_id)
        usage = await DictionaryRepository.stop_usage(self._session, stop_id)
        before = self._stop_record(stop, usage)
        if await DictionaryRepository.rename_stop(self._session, stop, name=name) is None:
            raise DictionaryEntryExistsError(
                message=f"остановка «{name.strip()}» уже есть в городе «{city.name}»",
            )
        await DictionaryRepository.relabel_stops(
            self._session,
            {stop.stop_id: compose_stop_name(city.name, stop.name)},
        )
        after = self._stop_record(stop, usage)
        await record_audit(
            self._session,
            action=AuditAction.DICTIONARY_UPDATED,
            target_type=AuditTargetType.DICTIONARY,
            target_id=stop.stop_id,
            before=before,
            after=after,
        )
        return after

    async def delete_city(self, city_id: UUID) -> None:
        """Remove a city nothing stands on, together with its stops."""
        city = await self._require_city(city_id)
        summary = await DictionaryRepository.city_summary(self._session, city_id)
        if summary.usage.is_used:
            raise DictionaryEntryInUseError(message=self._in_use_message("город", city.name, summary.usage))
        before = self._city_record(city, summary)
        await DictionaryRepository.delete_city(self._session, city)
        await record_audit(
            self._session,
            action=AuditAction.DICTIONARY_DELETED,
            target_type=AuditTargetType.DICTIONARY,
            target_id=city_id,
            before=before,
        )

    async def delete_stop(self, city_id: UUID, stop_id: UUID) -> None:
        """Remove a stop nothing stands on."""
        await self._require_city(city_id)
        stop = await self._require_stop(city_id, stop_id)
        usage = await DictionaryRepository.stop_usage(self._session, stop_id)
        if usage.is_used:
            raise DictionaryEntryInUseError(message=self._in_use_message("остановка", stop.name, usage))
        before = self._stop_record(stop, usage)
        await DictionaryRepository.delete_stop(self._session, stop)
        await record_audit(
            self._session,
            action=AuditAction.DICTIONARY_DELETED,
            target_type=AuditTargetType.DICTIONARY,
            target_id=stop_id,
            before=before,
        )

    async def _carry_own_point(self, city: City, previous_name: str) -> None:
        """Rename the point that only existed because the city needed one.

        A city entered without a boarding point is stored with a stop of the city's own
        name — that is what lets the label collapse to «Ялта» instead of «Ялта (Ялта)».
        That stop is not a name anybody chose, so it has to follow the city: otherwise
        correcting «Симферопль» to «Симферополь» would surface the typo again on the side,
        as «Симферополь (Симферопль)».

        There is at most one such stop, because the name is unique inside its city. If the
        city already holds a real point under the new spelling, the mirror keeps its old
        name: that collision is two genuinely different entries, and merging them is a
        decision this service deliberately does not make on its own.
        """
        mirror = await DictionaryRepository.find_stop(self._session, city_id=city.city_id, name=previous_name)
        if mirror is not None:
            await DictionaryRepository.rename_stop(self._session, mirror, name=city.name)

    async def _relabel_city(self, city_id: UUID) -> None:
        """Rewrite the stored label of every stop of one city after the city was renamed."""
        entries = await DictionaryRepository.labelled_stops(self._session, city_id=city_id)
        await DictionaryRepository.relabel_stops(
            self._session,
            {entry.stop_id: compose_stop_name(entry.city_name, entry.stop_name) for entry in entries},
        )

    @staticmethod
    def _in_use_message(kind: str, name: str, usage: EntryUsageDTO) -> str:
        """Say what exactly stands on the entry, so the dispatcher knows where to look.

        Counts are written as «рейсов — 3» rather than agreed with the number: one phrasing
        that reads correctly for any count beats a declension table living in the backend.
        """
        parts = []
        if usage.trips:
            parts.append(f"рейсов — {usage.trips}")
        if usage.routes:
            parts.append(f"маршрутов — {usage.routes}")
        return f"{kind} «{name}» используется ({', '.join(parts)}) — сначала уберите запись оттуда"

    @staticmethod
    def _city_record(city: City, summary: CitySummaryDTO) -> CityRecordDTO:
        return CityRecordDTO(
            city_id=city.city_id,
            name=city.name,
            stop_count=summary.stop_count,
            in_use=summary.usage.is_used,
        )

    @staticmethod
    def _stop_record(stop: Stop, usage: EntryUsageDTO) -> StopRecordDTO:
        return StopRecordDTO(stop_id=stop.stop_id, city_id=stop.city_id, name=stop.name, in_use=usage.is_used)

    async def _require_city(self, city_id: UUID) -> City:
        city = await DictionaryRepository.get_city(self._session, city_id)
        if city is None:
            raise CityNotFoundError
        return city

    async def _require_stop(self, city_id: UUID, stop_id: UUID) -> Stop:
        stop = await DictionaryRepository.get_stop(self._session, stop_id)
        if stop is None or stop.city_id != city_id:
            raise StopNotFoundError
        return stop
