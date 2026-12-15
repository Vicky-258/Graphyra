"""Graphyra-Core: minimal, stdlib-only document model, corpus construction & contextualized lexical retrieval."""

from graphyra_core.adapters import DocumentAdapter, LegacyKnowledgeDocumentAdapter
from graphyra_core.chunking import ChunkPolicy, ProvenanceChunk, StructuralChunker
from graphyra_core.corpus import (
    ArtifactRecord,
    ChunkRecord,
    ReadOnlyCorpus,
    format_contextualized_text,
)
from graphyra_core.corpus_builder import BuildReport, CorpusStore, build_independent_corpus
from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.lexical_index import (
    VERIFIED_CORPUS_ALIASES,
    AliasEntry,
    ContextualizedFTS5Index,
    LexicalHit,
    expand_query_with_aliases,
)
from graphyra_core.narrative_filter import (
    DEFAULT_WIKI_RULE,
    FilterDecision,
    FilteredDocument,
    NarrativeFilter,
    SourceFilterRule,
)
from graphyra_core.serialization import (
    SCHEMA_VERSION,
    UnsupportedSchemaVersionError,
    document_from_dict,
    document_from_json,
    document_to_dict,
    document_to_json,
)
from graphyra_core.validation import DocumentValidationError, validate_document

__all__ = [
    "ArtifactRecord",
    "ChunkRecord",
    "ReadOnlyCorpus",
    "format_contextualized_text",
    "AliasEntry",
    "LexicalHit",
    "ContextualizedFTS5Index",
    "VERIFIED_CORPUS_ALIASES",
    "expand_query_with_aliases",
    "Block",
    "BlockKind",
    "Section",
    "Document",
    "DocumentValidationError",
    "validate_document",
    "SCHEMA_VERSION",
    "UnsupportedSchemaVersionError",
    "document_to_dict",
    "document_from_dict",
    "document_to_json",
    "document_from_json",
    "DocumentAdapter",
    "LegacyKnowledgeDocumentAdapter",
    "SourceFilterRule",
    "DEFAULT_WIKI_RULE",
    "FilterDecision",
    "FilteredDocument",
    "NarrativeFilter",
    "ChunkPolicy",
    "ProvenanceChunk",
    "StructuralChunker",
    "BuildReport",
    "CorpusStore",
    "build_independent_corpus",
]
