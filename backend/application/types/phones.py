"""One definition of when two written phone numbers mean the same person.

A mobile gets typed as `+7 999 123-45-67` by one dispatcher, `8(999)1234567` by the next and
`9991234567` by the third. All three must resolve to one person, otherwise the same driver is
entered twice and the trip that carries them points at whichever copy happened to be picked —
and the same passenger, having typed their number a second way, gets a second account with
none of their bookings in it.

The comparison key is stored next to the number as written, and uniqueness is enforced on the
key: the person keeps their own spelling on screen, the database keeps one of them.

This lives beside `naming` rather than in one domain's package because it is vocabulary, not
a rule about drivers: drivers, customers and phone verification all fold a number the same
way, and the moment two of them disagreed, one human would become two rows.
"""

import re

_NON_DIGITS = re.compile(r"\D+")

_RUSSIAN_NUMBER_LENGTH = 11
_LOCAL_NUMBER_LENGTH = 10
_TRUNK_PREFIXES = ("7", "8")

_AREA_CODE_END = 3
_EXCHANGE_END = 6
_PAIR_END = 8


def phone_fragments(value: str) -> tuple[str, ...]:
    """Return every reading of a typed fragment that a stored key could legitimately match.

    Search has to fold what the dispatcher types the same way uniqueness folds it, or the two
    disagree: «4567» is a tail of the stored `+79991234567`, and «8999» is the same prefix the
    key holds as `7999`. But a fragment is not a number, and a leading «8» is ambiguous — it
    is the trunk prefix in «8999», and an ordinary digit in the tail «8567». Guessing one
    reading loses the other, so both are returned and the query matches either.
    """
    digits = _NON_DIGITS.sub("", value)
    if not digits:
        return ()
    if digits[0] == "8":
        return (digits, "7" + digits[1:])
    return (digits,)


def normalize_phone(value: str) -> str:
    """Return the comparison key for a phone, or an empty string if it is not one.

    Russian numbers only, in the three shapes they are actually typed: with `+7`, with the
    trunk `8`, or as ten digits with the country code left out. Anything else returns empty
    rather than a mangled key — a number that cannot be dialled must be refused at the edge,
    not stored as something unique-looking that no one can call.
    """
    digits = _NON_DIGITS.sub("", value)
    if len(digits) == _RUSSIAN_NUMBER_LENGTH and digits[0] in _TRUNK_PREFIXES:
        return "+7" + digits[1:]
    if len(digits) == _LOCAL_NUMBER_LENGTH:
        return "+7" + digits
    return ""


def format_phone(value: str) -> str:
    """Return the number the way every screen shows it: «+7 999 123-45-67».

    Stored next to the comparison key rather than built at each call site, so the dispatcher's
    list, the picker and the passenger's page cannot end up spelling one number three ways.
    The two columns stop being a duplicate here: one is read by people, the other compared by
    the database.

    A value that is not a Russian number comes back untouched — nothing else can be laid out
    in these groups, and mangling it would hide the problem instead of showing it.
    """
    key = normalize_phone(value)
    if not key:
        return value.strip()
    digits = key[2:]
    return (
        f"+7 {digits[:_AREA_CODE_END]} "
        f"{digits[_AREA_CODE_END:_EXCHANGE_END]}-"
        f"{digits[_EXCHANGE_END:_PAIR_END]}-"
        f"{digits[_PAIR_END:]}"
    )
