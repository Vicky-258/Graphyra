"""Ingestion adapters for converting external formats into canonical Documents."""

from graphyra_core.adapters.base import DocumentAdapter
from graphyra_core.adapters.legacy import LegacyKnowledgeDocumentAdapter

__all__ = ["DocumentAdapter", "LegacyKnowledgeDocumentAdapter"]
