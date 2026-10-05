"""What a stop does for passengers once it sits inside a run.

One rule with two callers: reversing a route and generating trips from one both have to
answer it, and an answer that differed between them would sell fares on one leg that the
other refuses. It lives beside them rather than inside either.
"""

from typing import NamedTuple


class StopRolesDTO(NamedTuple):
    """Whether one stop of a run takes passengers on, lets them off, or both."""

    pickup_allowed: bool
    dropoff_allowed: bool


def stop_roles(index: int, last: int, *, pickup_allowed: bool, dropoff_allowed: bool) -> StopRolesDTO:
    """Pin the ends of a run and leave everything between them as it was asked for.

    A run has to be boardable where it starts and alightable where it ends, whatever those
    two stops did inside the fuller route they came from — dropping an endpoint promotes its
    neighbour, and the promoted stop takes on the endpoint's job. The mirror halves of that
    rule are just as fixed: nobody alights at the origin and nobody boards at the terminus.
    """
    if index == 0:
        return StopRolesDTO(pickup_allowed=True, dropoff_allowed=False)
    if index == last:
        return StopRolesDTO(pickup_allowed=False, dropoff_allowed=True)
    return StopRolesDTO(pickup_allowed=pickup_allowed, dropoff_allowed=dropoff_allowed)
