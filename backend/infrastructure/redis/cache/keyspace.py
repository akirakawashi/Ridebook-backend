"""Namespaced Redis keys, built in one place instead of formatted at each call site.

One flat keyspace is shared by everything this process stores, so the only thing keeping a
counter of sent codes from colliding with a session token is the prefix people remember to
type. This makes the prefix a value that is declared once and nested by name, so a key can
only be built from a namespace that actually exists.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CacheKeyspace:
    """An immutable prefix for one family of Redis keys."""

    prefix: str

    @classmethod
    def from_prefix(cls, prefix: str) -> "CacheKeyspace":
        """Create a keyspace from an explicit prefix."""
        return cls(prefix)

    def scope(self, *parts: str) -> "CacheKeyspace":
        """Create a nested keyspace by appending prefix parts."""
        return type(self)(prefix=":".join((self.prefix, *parts)))

    def template(self, template: str = "") -> str:
        """Return the fully-prefixed key template."""
        return f"{self.prefix}:{template}" if template else self.prefix

    def key(self, template: str, /, **values: object) -> str:
        """Render a concrete key from a template and its values."""
        return self.template(template).format(**values)
