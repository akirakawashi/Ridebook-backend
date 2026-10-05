"""How a city and a boarding point become one passenger-facing stop label.

One rule, in one place: trips, routes and bookings all show the same stop the same way,
and anything that needs the parts back gets them from the same function that joined them.

The point goes in brackets after the city — «Симферополь (Ашан)». A dash between them read
as a journey rather than a place: «Симферополь - Ашан → Евпатория - Горы» looks like four
towns, and the passenger has to work out which two are the ones they are travelling
between. Brackets say «this is one stop, inside this city» without any working out.
"""

STOP_OPEN = " ("
STOP_CLOSE = ")"


def compose_stop_name(city_name: str, stop_name: str) -> str:
    """Join a city and a point into the label a passenger reads.

    A city whose only point carries the city's own name shows as just «Ялта» rather than
    «Ялта (Ялта)», which is what lets the dispatcher leave the point blank entirely.
    """
    normalized_city = city_name.strip()
    normalized_stop = stop_name.strip()
    if normalized_city.casefold() == normalized_stop.casefold():
        return normalized_city
    return f"{normalized_city}{STOP_OPEN}{normalized_stop}{STOP_CLOSE}"


def split_stop_name(value: str) -> tuple[str, str]:
    """Take a stored label apart again, for read models that only carry the label.

    Safe because it undoes `compose_stop_name`, which built the value: the split happens at
    the first bracket, so a point that carries brackets of its own — «Ашан (вход Б)» —
    comes back whole. It is deliberately never used on input: guessing a city out of
    whatever string a client sends is how «Симферополь, Ашан» ends up in the dictionary as
    a city of its own.
    """
    normalized_value = value.strip()
    if not normalized_value:
        return "", ""
    if STOP_OPEN in normalized_value and normalized_value.endswith(STOP_CLOSE):
        city_name, _, stop_name = normalized_value.partition(STOP_OPEN)
        city_name = city_name.strip()
        return city_name, stop_name[: -len(STOP_CLOSE)].strip() or city_name
    return normalized_value, normalized_value
