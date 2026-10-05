"""Passenger accounts: contracts and the use-case service."""

from .models import CustomerNameDTO
from .service import CustomerService

__all__ = ["CustomerNameDTO", "CustomerService"]
