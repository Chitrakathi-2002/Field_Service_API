from collections.abc import Sequence
from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class PaginationMeta(BaseModel):
    page: int
    page_size: int
    total: int


class ApiResponse(BaseModel, Generic[T]):
    data: T


class PaginatedResponse(BaseModel, Generic[T]):
    data: list[T]
    meta: PaginationMeta


class MessageResponse(BaseModel):
    message: str


def paginated(items: Sequence[T], *, page: int, page_size: int, total: int) -> PaginatedResponse[T]:
    """The standard envelope for one page of a list."""
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )
