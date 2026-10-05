"""One definition of when two written plates mean the same vehicle.

Russian plates are officially Cyrillic, but only the twelve letters that look identical in
Latin are ever used — so `х333хх82` gets typed with a Cyrillic «х» by one dispatcher and a
Latin «x» by the next, with or without spaces and dashes. Both must resolve to a single
registry entry, otherwise the same bus is entered twice and the trip that carries it points
at whichever copy happened to be picked.

The comparison key is stored next to the plate as written, and uniqueness is enforced on the
key: the dispatcher keeps their own spelling on screen, the database keeps one vehicle.
"""

import re

# Only these twelve Cyrillic letters appear on Russian plates, and each has a Latin twin.
_LATIN_TO_CYRILLIC = str.maketrans(
    {
        "A": "А",
        "B": "В",
        "E": "Е",
        "K": "К",
        "M": "М",
        "H": "Н",
        "O": "О",
        "P": "Р",
        "C": "С",
        "T": "Т",
        "Y": "У",
        "X": "Х",
    },
)

_SEPARATORS = re.compile(r"[\s\-_.]+")


def normalize_plate(value: str) -> str:
    """Return the comparison key for a plate held in Python.

    Case, separators and the Latin/Cyrillic lookalikes are folded away; everything else is
    left alone, so a foreign or non-standard plate still normalizes to something stable
    rather than being mangled into a collision.
    """
    return _SEPARATORS.sub("", value.strip().upper()).translate(_LATIN_TO_CYRILLIC)
