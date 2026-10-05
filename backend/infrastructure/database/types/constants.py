"""Column widths that exist purely because storage needs a size.

Nothing outside ``backend.infrastructure.database`` should need these — they carry no business
meaning. Values that *do* constrain the domain (seat counts, stop counts, money
precision) live in ``backend.application.types.constants`` and are imported from
there, so validation and storage share one source of truth.
"""

from backend.application.types.constants import PERSON_NAME_MAX_LENGTH

AMOUNT_MAX_DIGITS = 13
CURRENCY_MAX_LENGTH = 3

TOKEN_MAX_LENGTH = 64
REQUEST_FINGERPRINT_LENGTH = 64

#: Widths for what a browser tells us about itself. Both are stored to make a list of active
#: sessions readable by its owner, never to decide anything, so an overlong header is clipped
#: rather than refused. 45 characters is the longest textual IPv6 address.
USER_AGENT_MAX_LENGTH = 512
IP_ADDRESS_MAX_LENGTH = 45

#: Three name parts joined by two spaces: a folded full name can be that long and no longer.
#: Shared by everyone who stores people — drivers and customers fold names the same way.
NAME_KEY_MAX_LENGTH = PERSON_NAME_MAX_LENGTH * 3 + 2


PAYMENT_REFERENCE_MAX_LENGTH = 128

ENUM_MAX_LENGTH = 32

AUDIT_ACTOR_MAX_LENGTH = 64
AUDIT_TARGET_ID_MAX_LENGTH = 64
