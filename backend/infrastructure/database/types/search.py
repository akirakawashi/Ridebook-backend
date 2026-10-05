"""LIKE mechanics for typed queries.

Only about SQL: how a user's string is made safe to put inside a `LIKE` pattern. What
counts as the same name is a product rule and lives in `application.types.naming`; the
value arriving here is already folded by whichever rule its column uses — «ё» for a
dictionary name, Latin lookalikes for a plate.
"""


def _escape_like(value: str) -> str:
    """Escape LIKE wildcards so a typed `%` matches a literal percent sign.

    Without this a search for «%» quietly turns into "everything".

    Private on purpose: callers ask for a pattern, not for an escaped string. Every place
    that pasted the escaping and the percent signs together for itself was one more chance to
    forget one of the two halves — and two of them forgot both.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def contains_pattern(folded_query: str) -> str:
    """Return the "appears anywhere" pattern for an already folded query.

    Folded by the caller rather than here: this module must not have an opinion about
    which spellings are the same, or it would end up carrying one rule per column.
    """
    return f"%{_escape_like(folded_query)}%"


def starts_with_pattern(folded_query: str) -> str:
    """Return the "begins with" pattern for an already folded query.

    Separate from `contains_pattern` rather than a second element beside it: most callers
    only ever match anywhere, and only ranking — where a name that starts with what was
    typed is offered first — asks for both.
    """
    return f"{_escape_like(folded_query)}%"
