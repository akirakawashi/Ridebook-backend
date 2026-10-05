"""Shared SQLModel base metadata."""

from sqlalchemy import MetaData
from sqlmodel import SQLModel


class BaseModel(SQLModel):
    """Base SQLModel class with project-owned metadata."""

    metadata = MetaData()
