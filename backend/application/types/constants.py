"""Domain bounds and money precision — the single source of truth for validation.

These are business rules, not storage details: they cap what a dispatcher may
publish and what a passenger may request, and the API advertises them in its
schema. The database imports them to size its columns accordingly, so storage
can never disagree with validation. Widths that exist only because a column
needs a length live in ``backend.infrastructure.database.types.constants`` instead.
"""

from zoneinfo import ZoneInfo

POINT_MAX_LENGTH = 200

PRICE_MAX_DIGITS = 10
PRICE_DECIMAL_PLACES = 2

TRIP_MIN_STOPS = 2
TRIP_MAX_STOPS = 100
SEATS_MAX_COUNT = 1000

#: How many registry entries the public showcase will list, for vehicles and drivers alike.
#: One number for both because it bounds one thing: the length of the About page.
SHOWCASE_MAX_ITEMS = 100

ROUTE_GENERATE_MAX_DATES = 180

PLATE_MAX_LENGTH = 32

PERSON_NAME_MAX_LENGTH = 100

PHONE_MAX_LENGTH = 32

#: Digits in a phone-verification code. A domain fact rather than a setting: six is what the
#: SMS autofill of both mobile platforms looks for and what a hand types without counting, so
#: another length would be a product decision, not a value in an env file. The API advertises
#: it as an exact length, which is also the only length that can match a stored digest.
VERIFICATION_CODE_LENGTH = 6

#: How many photos one vehicle carries. The card on the site is a shop window rather than an
#: album: eight shots are enough for the saloon and the luggage bay, and few enough to page.
VEHICLE_PHOTOS_MAX_COUNT = 8

IDEMPOTENCY_KEY_MIN_LENGTH = 8
IDEMPOTENCY_KEY_MAX_LENGTH = 128

#: Upper bound for a typed search query. Nothing worth finding is longer than the longest
#: name it could match, and an unbounded query is a free way to make the database work.
#: A city and a point joined into the label a passenger reads, `City (Point)`.
#: `POINT_MAX_LENGTH` bounds each of the two names on its own; the label is both of them plus
#: « (» and «)». Written down because it is not the same number: sized at one name's width,
#: the two longest legal halves together overflowed the column they were stored in, and a
#: request that had passed every rule died on it.
STOP_LABEL_MAX_LENGTH = POINT_MAX_LENGTH * 2 + 3

SEARCH_QUERY_MAX_LENGTH = POINT_MAX_LENGTH

CONTENT_TITLE_MAX_LENGTH = 200
CONTENT_TEXT_MAX_LENGTH = 2000
CONTENT_LINK_MAX_LENGTH = 500
CONTENT_LIST_MAX_ITEMS = 50
CONTENT_KEY_MAX_LENGTH = 64

MEDIA_URL_PREFIX = "/api/v1/media"
MEDIA_FILE_NAME_MAX_LENGTH = 255
MEDIA_OBJECT_KEY_MAX_LENGTH = 128
MEDIA_TYPE_MAX_LENGTH = 128

LOCAL_TIME_ZONE = ZoneInfo("Europe/Moscow")

#: The one currency the carrier sells in. A domain fact rather than a setting: prices,
#: bookings and every rendered amount assume it, and a second currency would be a feature,
#: not a value in an env file.
DEFAULT_CURRENCY = "RUB"
