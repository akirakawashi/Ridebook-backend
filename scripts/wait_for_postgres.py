"""Wait for Postgres to accept connections before running migrations."""

import asyncio
import sys

import asyncpg

from backend.config.database import DatabaseConfig

MAX_ATTEMPTS = 60
RETRY_DELAY_SECONDS = 1
db_settings = DatabaseConfig()


async def main() -> None:
    """Poll Postgres until it is ready or fail after the configured attempts."""
    last_error: Exception | None = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            connection = await asyncpg.connect(
                host=db_settings.host,
                port=db_settings.port,
                user=db_settings.user,
                password=db_settings.password.get_secret_value(),
                database=db_settings.database,
            )
            await connection.close()
        except (asyncpg.PostgresError, OSError, TimeoutError) as error:
            last_error = error
            target = f"{db_settings.host}:{db_settings.port}"
            sys.stderr.write(f"Waiting for Postgres at {target} ({attempt}/{MAX_ATTEMPTS})...\n")
            await asyncio.sleep(RETRY_DELAY_SECONDS)
        else:
            return

    sys.stderr.write(f"Postgres is not ready: {last_error}\n")
    sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
