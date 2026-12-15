"""Abstract base interface for Graphyra-Core document ingestion adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from graphyra_core.document import Document


class DocumentAdapter(ABC):
    """Converts a source-format payload into a validated canonical Document."""

    @abstractmethod
    def adapt(self, source: Any) -> Document:
        """Convert source payload into an immutable canonical Document."""
