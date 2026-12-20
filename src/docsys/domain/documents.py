"""Полная замена и утверждение относятся к последней редакции, не к действующей."""

from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID


@dataclass(frozen=True)
class Revision:
    document_id: UUID
    revision_id: UUID
    source: bytes = field(repr=False)


class RevisionConflict(Exception):
    def __init__(self, current: Revision | None = None) -> None:
        self.current = current
        super().__init__("Конфликт редакций")


def check_base(base: UUID | None, latest: UUID | None, read: Callable[[UUID], Revision]) -> None:
    if latest == base:
        return
    current = None
    if latest is not None:
        try:
            current = read(latest)
        except PermissionError:
            # Разрешение на правку само по себе не даёт права получить текст.
            pass
    raise RevisionConflict(current)
