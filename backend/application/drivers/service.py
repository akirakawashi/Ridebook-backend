"""Use-case service for the driver registry."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.drivers.models import (
    DriverCreateCommandDTO,
    DriverDefinitionDTO,
    DriverListResultDTO,
    DriverResultDTO,
    DriverShowcaseDTO,
    DriverShowcaseListDTO,
    DriverUpdateCommandDTO,
)
from backend.application.errors import DriverNotFoundError, DriverPhoneTakenError
from backend.application.types.constants import SHOWCASE_MAX_ITEMS
from backend.application.types.naming import full_name, normalize_name
from backend.application.types.phones import format_phone, normalize_phone, phone_fragments
from backend.infrastructure.database.repositories import DriverRepository, MediaRepository
from backend.infrastructure.database.tables import Driver


class DriverService:
    """Keep the list of people a dispatcher assigns to trips.

    Entries are archived rather than deleted, for the same reason vehicles are: a trip keeps
    pointing at the driver who ran it, and that link is what answers who was driving when a
    passenger complains or an insurer asks months later.
    """

    def __init__(self, session: AsyncSession) -> None:
        """Store the request-scoped database session."""
        self._session = session

    async def list_drivers(
        self,
        *,
        query: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> DriverListResultDTO:
        """Return one alphabetical page of drivers, live ones first."""
        drivers, total = await DriverRepository.list_page(
            self._session,
            query=query,
            phone_fragments=phone_fragments(query) if query else (),
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )
        return DriverListResultDTO(
            items=tuple(self._to_result(driver) for driver in drivers),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def list_showcase(self) -> DriverShowcaseListDTO:
        """Return the team the site shows: marked as public, and still working here.

        `is_public` answers whether to publish a person, not whether they may be dispatched:
        unticking it takes them off this page and changes nothing else. It does not hide
        them from a passenger holding a trip — that page names whoever is driving today.
        """
        drivers, _ = await DriverRepository.list_page(
            self._session,
            query=None,
            phone_fragments=(),
            include_archived=False,
            public_only=True,
            limit=SHOWCASE_MAX_ITEMS,
            offset=0,
        )
        return DriverShowcaseListDTO(
            items=tuple(
                DriverShowcaseDTO(
                    driver_id=driver.driver_id,
                    full_name=full_name(driver.last_name, driver.first_name, driver.middle_name),
                    role=driver.role,
                    experience=driver.experience,
                    phone=driver.phone,
                    photo=driver.photo,
                )
                for driver in drivers
            ),
        )

    async def get(self, driver_id: UUID) -> DriverResultDTO:
        """Return one driver."""
        return self._to_result(await self._require_driver(driver_id))

    async def create(self, command: DriverCreateCommandDTO) -> DriverResultDTO:
        """Add one driver, refusing a number the registry already holds."""
        await MediaRepository.lock_references(self._session)
        definition = command.definition
        phone_key = normalize_phone(definition.phone)
        await self._require_free_phone(phone_key)
        driver = await DriverRepository.create(
            self._session,
            Driver(
                last_name=definition.last_name.strip(),
                first_name=definition.first_name.strip(),
                middle_name=definition.middle_name.strip(),
                name_key=self._name_key(definition),
                phone=format_phone(definition.phone),
                phone_key=phone_key,
                role=definition.role.strip(),
                experience=definition.experience.strip(),
                photo=definition.photo,
                is_public=definition.is_public,
            ),
        )
        return self._to_result(driver)

    async def update(self, driver_id: UUID, command: DriverUpdateCommandDTO) -> DriverResultDTO:
        """Replace a driver's content.

        Nothing is copied anywhere on save: trips read the name and the number through the
        link, so a changed phone reaches every future passenger at once — which is the point.
        """
        await MediaRepository.lock_references(self._session)
        driver = await self._require_driver(driver_id)
        definition = command.definition
        phone_key = normalize_phone(definition.phone)
        await self._require_free_phone(phone_key, exclude_driver_id=driver_id)
        self._apply(driver, definition, phone_key=phone_key)
        return self._to_result(await DriverRepository.save(self._session, driver))

    async def set_archived(self, driver_id: UUID, *, archived: bool) -> DriverResultDTO:
        """Retire a driver or bring them back; trips they already run are untouched either way."""
        driver = await self._require_driver(driver_id)
        driver.is_archived = archived
        return self._to_result(await DriverRepository.save(self._session, driver))

    @staticmethod
    def _name_key(definition: DriverDefinitionDTO) -> str:
        """Fold the whole name into one search key, so «Иванов Иван» finds the person."""
        return normalize_name(full_name(definition.last_name, definition.first_name, definition.middle_name))

    @classmethod
    def _apply(cls, driver: Driver, definition: DriverDefinitionDTO, *, phone_key: str) -> None:
        driver.last_name = definition.last_name.strip()
        driver.first_name = definition.first_name.strip()
        driver.middle_name = definition.middle_name.strip()
        driver.name_key = cls._name_key(definition)
        driver.phone = format_phone(definition.phone)
        driver.phone_key = phone_key
        driver.role = definition.role.strip()
        driver.experience = definition.experience.strip()
        driver.photo = definition.photo
        driver.is_public = definition.is_public

    @staticmethod
    def _to_result(driver: Driver) -> DriverResultDTO:
        return DriverResultDTO(
            driver_id=driver.driver_id,
            last_name=driver.last_name,
            first_name=driver.first_name,
            middle_name=driver.middle_name,
            full_name=full_name(driver.last_name, driver.first_name, driver.middle_name),
            phone=driver.phone,
            role=driver.role,
            experience=driver.experience,
            photo=driver.photo,
            is_public=driver.is_public,
            is_archived=driver.is_archived,
            created_at=driver.created_at,
            updated_at=driver.updated_at,
        )

    async def _require_driver(self, driver_id: UUID) -> Driver:
        driver = await DriverRepository.get(self._session, driver_id)
        if driver is None:
            raise DriverNotFoundError
        return driver

    async def _require_free_phone(self, phone_key: str, *, exclude_driver_id: UUID | None = None) -> None:
        existing = await DriverRepository.find_by_phone_key(
            self._session,
            phone_key=phone_key,
            exclude_driver_id=exclude_driver_id,
        )
        if existing is not None:
            taken_by = full_name(existing.last_name, existing.first_name, existing.middle_name)
            raise DriverPhoneTakenError(message=f"телефон «{existing.phone}» уже записан за «{taken_by}»")
