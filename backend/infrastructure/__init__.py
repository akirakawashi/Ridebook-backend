"""Adapters for everything outside the process: the database, object storage, SMS.

No mail adapter, and there will not be one: the passenger is reached by phone or not at all.

Use cases import what is here directly — a repository, a storage client, a transport — and
that is the intended direction, not a shortcut taken under time pressure. What points the
other way is the exception, and there are exactly three kinds of it: a package here
implements a port declared in `application` when a config flag chooses between
implementations, raises an error from `application.errors`, or reads the shared vocabulary in
`application.types`. Nothing here ever imports a use case.

Nothing above the use cases reaches in either: `api` does not import this package at all.
"""
