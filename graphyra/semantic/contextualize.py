from typing import Optional
from graphyra.models.chunk import Chunk


def format_contextualized_chunk(chunk: Chunk, artifact_title: Optional[str] = None) -> str:
    """
    Formats a contextualized representation of a chunk for embedding/lexical indexing
    without mutating chunk.content, chunk.id, or chunk.metadata.
    """
    content = chunk.content or ""
    if content.startswith("[Page:"):
        return content

    meta = chunk.metadata or {}
    section = meta.get("section_title") or meta.get("section_id")

    parts = []
    if artifact_title and str(artifact_title).strip():
        parts.append(f"Page: {str(artifact_title).strip()}")
    if section and str(section).strip():
        parts.append(f"Section: {str(section).strip()}")

    if not parts:
        return content

    header = "[" + " | ".join(parts) + "]"
    return f"{header}\n{content}" if content else header
