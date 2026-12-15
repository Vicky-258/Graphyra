"""Validation rules for Graphyra-Core canonical documents."""

from __future__ import annotations

from typing import Any, List, Mapping, Set

from graphyra_core.document import Block, Document, Section


class DocumentValidationError(ValueError):
    """Raised when a Document, Section, or Block violates structural integrity."""


def _is_json_compatible(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, (list, tuple)):
        return all(_is_json_compatible(v) for v in value)
    if isinstance(value, Mapping):
        return all(isinstance(k, str) and _is_json_compatible(v) for k, v in value.items())
    return False


def _validate_metadata(meta: Mapping[str, Any], scope: str, errors: List[str]) -> None:
    if not isinstance(meta, Mapping):
        errors.append(f"{scope}: metadata must be a mapping.")
        return
    for k, v in meta.items():
        if not isinstance(k, str) or not k.strip():
            errors.append(f"{scope}: metadata keys must be non-empty strings (got {k!r}).")
        elif not _is_json_compatible(v):
            errors.append(f"{scope}: metadata['{k}'] contains unsupported non-JSON-compatible value.")


def validate_document(doc: Document) -> None:
    """Validate a canonical Document, raising DocumentValidationError with clear diagnostics."""
    errors: List[str] = []

    if not isinstance(doc, Document):
        raise DocumentValidationError(f"Expected Document instance, got {type(doc).__name__}.")

    if not isinstance(doc.id, str) or not doc.id.strip():
        errors.append("Document.id must be a non-empty string.")
    if not isinstance(doc.title, str) or not doc.title.strip():
        errors.append("Document.title must be a non-empty string.")
    if not isinstance(doc.source_type, str) or not doc.source_type.strip():
        errors.append("Document.source_type must be a non-empty string.")
    _validate_metadata(doc.metadata, "Document", errors)

    seen_sec_ids: Set[str] = set()
    seen_orders: Set[int] = set()

    for s_idx, sec in enumerate(doc.sections):
        s_scope = f"Section[{s_idx}]"
        if not isinstance(sec, Section):
            errors.append(f"{s_scope}: expected Section, got {type(sec).__name__}.")
            continue
        if not isinstance(sec.id, str) or not sec.id.strip():
            errors.append(f"{s_scope}: id must be a non-empty string.")
        elif sec.id in seen_sec_ids:
            errors.append(f"{s_scope}: duplicate section id '{sec.id}'.")
        else:
            seen_sec_ids.add(sec.id)

        if not isinstance(sec.title, str) or not sec.title.strip():
            errors.append(f"{s_scope} ('{sec.id}'): title must be a non-empty string.")

        if isinstance(sec.order, bool) or not isinstance(sec.order, int) or sec.order < 0:
            errors.append(f"{s_scope} ('{sec.id}'): order must be a non-negative integer (got {sec.order!r}).")
        elif sec.order in seen_orders:
            errors.append(f"{s_scope} ('{sec.id}'): duplicate section order {sec.order}.")
        else:
            seen_orders.add(sec.order)

        _validate_metadata(sec.metadata, f"{s_scope} ('{sec.id}')", errors)

        seen_blk_ids: Set[str] = set()
        for b_idx, blk in enumerate(sec.blocks):
            b_scope = f"{s_scope}.Block[{b_idx}]"
            if not isinstance(blk, Block):
                errors.append(f"{b_scope}: expected Block, got {type(blk).__name__}.")
                continue
            if not isinstance(blk.id, str) or not blk.id.strip():
                errors.append(f"{b_scope}: id must be a non-empty string.")
            elif blk.id in seen_blk_ids:
                errors.append(f"{b_scope}: duplicate block id '{blk.id}' in section '{sec.id}'.")
            else:
                seen_blk_ids.add(blk.id)

            if not isinstance(blk.kind, str) or not blk.kind.strip():
                errors.append(f"{b_scope} ('{blk.id}'): kind must be a non-empty string.")

            if blk.content is None:
                errors.append(f"{b_scope} ('{blk.id}'): content must not be None (use '' for empty text).")
            elif not _is_json_compatible(blk.content):
                errors.append(f"{b_scope} ('{blk.id}'): content must be JSON-compatible.")

            _validate_metadata(blk.metadata, f"{b_scope} ('{blk.id}')", errors)

    if errors:
        raise DocumentValidationError("Document validation failed:\n- " + "\n- ".join(errors))
