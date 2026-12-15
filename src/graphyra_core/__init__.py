"""Graphyra-Core: minimal, stdlib-only contextualized corpus & lexical retrieval."""

from graphyra_core.corpus import (
    ArtifactRecord,
    ChunkRecord,
    ReadOnlyCorpus,
    format_contextualized_text,
)
from graphyra_core.lexical_index import (
    VERIFIED_CORPUS_ALIASES,
    AliasEntry,
    ContextualizedFTS5Index,
    LexicalHit,
    expand_query_with_aliases,
)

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
]
