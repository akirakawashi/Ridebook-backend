"""What makes two names "the same name" across the product.

Passengers type «Щелкино» far more often than «Щёлкино», and nobody is consistent about
capitals. Both spellings have to resolve to one dictionary entry, so a name carries two
values everywhere: the spelling a human entered, and the key everything compares by.

The rule lives here rather than in the schema on purpose. It is a decision about the
product — which names count as one — not about storage, and the database only has to hold
the key it is given. Same shape as `vehicles.plates`, which folds Latin lookalikes in a
plate for exactly the same reason.
"""

_YO = "ё"
_YE = "е"


def normalize_name(value: str) -> str:
    """Return the comparison key for one name."""
    return value.strip().casefold().replace(_YO, _YE)


def full_name(last_name: str, first_name: str, middle_name: str) -> str:
    """Join the name parts the way a person is addressed on paper: «Иванов Иван Иванович».

    Kept as one function rather than composed at each call site: the passenger, the picker in
    the admin panel and the trip list must spell the same person the same way, and three
    copies of a join are three chances for one of them to drop the patronymic. Drivers and
    customers are spelled by this one function for the same reason their numbers are folded
    by one rule.
    """
    return " ".join(part for part in (last_name.strip(), first_name.strip(), middle_name.strip()) if part)
