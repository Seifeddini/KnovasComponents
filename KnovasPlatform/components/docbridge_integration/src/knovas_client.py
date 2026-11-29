"""
Knovas API client for document synchronization.
Handles communication with Knovas knowledge base API.
"""

import contextlib
import ssl
import requests
import urllib3
import logging
from typing import Iterator, List, Dict, Any, Optional, Tuple, Union
from urllib.parse import quote
from datetime import datetime, timezone
import time
import os
import threading
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from tempfile import NamedTemporaryFile
from tenacity import (
    RetryError,
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type
)

from config_loader import get_config
from doc_fields_view import display_title as _doc_fields_display_title
from part_metadata import enrich_transmit_parts_with_location


logger = logging.getLogger(__name__)


# Only transient transport failures are safe to retry. HTTPError (raised by
# raise_for_status on 4xx/5xx) is a RequestException subclass but MUST NOT be
# retried: retrying a 4xx/5xx on a state-changing POST duplicates ingestion.
_RETRYABLE_REQUEST_EXCEPTIONS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)


def _normalize_semantix_similarity_value(raw: Any) -> float:
    """Map API number to [0, 1] (handles percentages 0–100)."""
    try:
        f = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if f > 1.0:
        if f <= 100.0:
            f = f / 100.0
        else:
            f = 1.0
    return max(0.0, min(1.0, f))


def _similarity_from_cosine_distance(item: Dict[str, Any]) -> Optional[float]:
    """Knovas: low distance = good match → internal score = 1 - distance (higher better)."""
    for k in ('cosine_distance', 'cosineDistance', 'CosineDistance'):
        if k not in item or item[k] is None:
            continue
        d = _normalize_semantix_similarity_value(item[k])
        return max(0.0, min(1.0, 1.0 - d))
    return None


def _extract_semantix_query_similarity(item: Dict[str, Any]) -> float:
    """
    Read match quality from Knovas /secured/query items.

    Prefer cosine_similarity (higher = better), then final_score (common secured-query
    field). If only cosine_distance is present, use 1 - distance as the internal score
    for sorting and min_similarity_score.
    """
    for k in ('cosine_similarity', 'cosineSimilarity', 'CosineSimilarity'):
        if k not in item or item[k] is None:
            continue
        return _normalize_semantix_similarity_value(item[k])

    for k in ('final_score', 'FinalScore'):
        if k not in item or item[k] is None:
            continue
        return _normalize_semantix_similarity_value(item[k])

    dist_score = _similarity_from_cosine_distance(item)
    if dist_score is not None:
        return dist_score

    keys = (
        'similarity',
        'Similarity',
        'score',
        'Score',
        'match_score',
        'MatchScore',
        'relevanceScore',
        'RelevanceScore',
        'relevance',
        'Relevance',
    )
    for k in keys:
        if k not in item or item[k] is None:
            continue
        return _normalize_semantix_similarity_value(item[k])
    for nest_key in ('metadata', 'meta', 'Meta'):
        nest = item.get(nest_key)
        if not isinstance(nest, dict):
            continue
        for k in ('cosine_similarity', 'cosineSimilarity', 'CosineSimilarity'):
            if k not in nest or nest[k] is None:
                continue
            return _normalize_semantix_similarity_value(nest[k])
        for k in ('final_score', 'FinalScore'):
            if k not in nest or nest[k] is None:
                continue
            return _normalize_semantix_similarity_value(nest[k])
        sd = _similarity_from_cosine_distance(nest)
        if sd is not None:
            return sd
        for k in keys:
            if k not in nest or nest[k] is None:
                continue
            return _normalize_semantix_similarity_value(nest[k])
    for k, v in item.items():
        if not isinstance(k, str) or v is None:
            continue
        lk = k.lower()
        if 'similarity' in lk or lk == 'relevance':
            return _normalize_semantix_similarity_value(v)
    return 0.0


def _secured_query_field_empty(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str) and not val.strip():
        return True
    if isinstance(val, list) and len(val) == 0:
        return True
    return False


def _merge_secured_query_result_rows(
    primary: List[Any],
    secondary: List[Any],
) -> List[Dict[str, Any]]:
    """
    Merge top-level secured/query rows with nested data.results rows.

    Some API builds return pointers/scores at the top level and page_number,
    sentence_number, top_chunks only under data.results for the same index.
    """
    if not secondary:
        return [r for r in primary if isinstance(r, dict)]
    if not primary:
        return [r for r in secondary if isinstance(r, dict)]

    fill_keys = (
        "pointer",
        "Pointer",
        "identifier",
        "Identifier",
        "document_uuid",
        "documentUuid",
        "DocumentUuid",
        "page_number",
        "pageNumber",
        "PageNumber",
        "page",
        "Page",
        "sentence_number",
        "sentenceNumber",
        "SentenceNumber",
        "sentence",
        "Sentence",
        "top_chunks",
        "topChunks",
        "TopChunks",
        "ingested_summary",
        "ingestedSummary",
        "IngestedSummary",
        "cosine_similarity",
        "cosineSimilarity",
        "CosineSimilarity",
        "cosine_distance",
        "cosineDistance",
        "CosineDistance",
        "final_score",
        "FinalScore",
    )

    def _pointer(row: Dict[str, Any]) -> str:
        return str(row.get("pointer") or row.get("Pointer") or row.get("identifier") or "")

    secondary_by_ptr = {
        _pointer(s): s for s in secondary if isinstance(s, dict) and _pointer(s)
    }

    merged: List[Dict[str, Any]] = []
    for i, row in enumerate(primary):
        if not isinstance(row, dict):
            continue
        fill: Dict[str, Any] = {}
        if i < len(secondary) and isinstance(secondary[i], dict):
            fill = secondary[i]
        else:
            ptr = _pointer(row)
            if ptr and ptr in secondary_by_ptr:
                fill = secondary_by_ptr[ptr]

        combined = dict(fill)
        combined.update(row)
        for key in fill_keys:
            if _secured_query_field_empty(combined.get(key)) and not _secured_query_field_empty(
                fill.get(key)
            ):
                combined[key] = fill.get(key)
        merged.append(combined)

    seen = {_pointer(m) for m in merged if _pointer(m)}
    for s in secondary:
        if not isinstance(s, dict):
            continue
        ptr = _pointer(s)
        if ptr and ptr not in seen:
            merged.append(dict(s))
            seen.add(ptr)
    return merged


def _unwrap_secured_query_response(result: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normalize /secured/query JSON whether the API returns a flat body or nests
    fields under `data` (see Analytics Integration Guide vs Client guide).
    """
    data = result.get("data")
    if not isinstance(data, dict):
        return result

    out = dict(result)
    inner_results = data.get("results")
    if inner_results is None:
        inner_results = data.get("hits")
    top_results = out.get("results")
    if top_results is None:
        top_results = out.get("hits")

    if isinstance(inner_results, list):
        if isinstance(top_results, list) and top_results:
            out["results"] = _merge_secured_query_result_rows(top_results, inner_results)
        elif not top_results:
            out["results"] = inner_results

    if out.get("pointers") is None:
        out["pointers"] = data.get("pointers")
    if out.get("result_count") is None:
        out["result_count"] = data.get("result_count")
    if out.get("query_session_id") is None:
        out["query_session_id"] = data.get("query_session_id")
    if out.get("status") is None:
        out["status"] = data.get("status")
    if out.get("message") is None:
        out["message"] = data.get("message")
    # The honesty keys (no_strong_matches, the where echo, ...) travel at the
    # top level today; a nested build must not lose them, because a missing
    # `where` echo reads as "not filtered" and withholds the results.
    for key in ("no_strong_matches", "no_results_reason", "relevance_gate_applied",
                "meta", "where", "return_fields", "auto_scope"):
        if key not in out and key in data:
            out[key] = data[key]
    return out


_INGESTED_SUMMARY_MAX_LEN = 4000


def _soft_truncate_summary(text: str) -> str:
    if len(text) <= _INGESTED_SUMMARY_MAX_LEN:
        return text
    return text[: _INGESTED_SUMMARY_MAX_LEN - 1].rstrip() + "…"


def _is_http_url(url: Any) -> bool:
    if not url or not isinstance(url, str):
        return False
    u = url.strip().lower()
    return u.startswith("https://") or u.startswith("http://")


def _display_title_for_hit(pointer: str, raw_title: Optional[Any]) -> str:
    """
    Prefer filename stem for RC/corpus pointers; Knovas title fields are often run-on text.
    """
    p = (pointer or "").strip().replace("\\", "/")
    base = p.rsplit("/", 1)[-1] if p else ""
    stem = Path(base).stem if base else ""
    title = str(raw_title or "").strip()
    if stem and (
        not title
        or len(title) > 100
        or title == p
        or title.lower().startswith(stem.lower() + " ")
    ):
        return stem[:500]
    return (title or stem or p or "Unbenanntes Dokument")[:500]


def _ingested_summary_text(value: Any) -> Optional[str]:
    """
    Normalize ingested_summary from Knovas /secured/query.

    API shape: {"present": bool, "text": str} (see Secure_API.md); older payloads may be plain strings.
    """
    if isinstance(value, str) and value.strip():
        return _soft_truncate_summary(value.strip())
    if isinstance(value, dict):
        if value.get("present") is False:
            return None
        for key in ("text", "summary", "content"):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                return _soft_truncate_summary(text.strip())
    return None


def _ingested_summary_from_hit(item: Dict[str, Any]) -> Optional[str]:
    """Document-level summary from Knovas query hit (top-level, metadata, or top_chunks[0])."""
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    for src in (item, meta):
        for k in ("ingested_summary", "ingestedSummary"):
            v = src.get(k) if isinstance(src, dict) else None
            text = _ingested_summary_text(v)
            if text:
                return text
    tc = _first_top_chunk(item)
    if isinstance(tc, dict):
        for k in ("ingested_summary", "ingestedSummary"):
            text = _ingested_summary_text(tc.get(k))
            if text:
                return text
    return None


def _chunk_text_from_hit(item: Dict[str, Any]) -> Optional[str]:
    """First non-empty chunk/snippet field from a query hit or nested metadata."""
    for k in ("snippet", "text", "chunk", "content", "body", "preview", "matched_text", "excerpt", "highlight"):
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    nest = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    for k in ("snippet", "text", "chunk", "content", "matched_text", "excerpt"):
        v = nest.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _document_date_from_hit(item: Dict[str, Any]) -> Any:
    """Best-effort document date from Knovas query hit (top-level and metadata)."""
    raw_meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    for src in (item, raw_meta):
        for k in (
            "date",
            "document_date",
            "timestamp",
            "created_at",
            "modified_at",
            "doc_date",
            "DocumentDate",
        ):
            v = src.get(k)
            if v is None:
                continue
            if isinstance(v, str) and not v.strip():
                continue
            return v
    return None


def _cap_path_keep_suffix(path: str, max_chars: int = 300) -> str:
    """Truncate long paths from the beginning so the end (e.g. filename) is kept."""
    if len(path) <= max_chars:
        return path
    return "…" + path[-(max_chars - 1) :]


def _normalize_semantix_path_for_init(raw: Optional[Any]) -> Optional[str]:
    """Path for init_document_transmission (max 2000, forward slashes)."""
    if raw is None:
        return None
    s = str(raw).strip().replace("\\", "/")
    if not s:
        return None
    low = s.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        if not s.startswith("/"):
            s = "/" + s.lstrip("/")
    if len(s) > 2000:
        s = s[:1999] + "…"
    return s


def _secured_init_fields_from_document(document: Dict[str, Any]) -> Dict[str, str]:
    """title, path, description for secured init (Client Integration Guide)."""
    out: Dict[str, str] = {}
    title = document.get("display_name") or document.get("title")
    if title is not None:
        title = str(title).strip()[:500] or None
    if not title:
        path_hint = document.get("path")
        if path_hint:
            ps = str(path_hint).strip()
            if ps.startswith("http://") or ps.startswith("https://"):
                try:
                    from urllib.parse import parse_qs, unquote, urlparse

                    qs = parse_qs(urlparse(ps).query)
                    vals = qs.get("file") or []
                    if vals:
                        raw = unquote(vals[0].split(";")[0]).strip()
                        title = raw[:500] if raw else None
                except Exception:
                    title = None
            if not title:
                stem = ps.replace("\\", "/").rstrip("/").split("/")[-1].split("?")[0]
                title = stem[:500] if stem else None
    if not title:
        did = document.get("doc_id")
        if did is not None:
            title = str(did).strip()[:500] or None
    if title:
        out["title"] = title
    path = _normalize_semantix_path_for_init(document.get("path"))
    if path:
        out["path"] = path
    desc = document.get("description")
    if desc is not None:
        ds = str(desc).strip()
        if ds:
            out["description"] = ds[:2000]
    return out


def _secured_transmit_parts_from_document(
    document: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, str], Optional[Dict[str, Any]]]:
    """
    Build init fields and transmit parts for secured single-document sync.

    Uses knovas_extract_upload when it is importable and content_base64 is
    present (extraction runs in a guarded child process with a wall-clock
    ceiling); otherwise one Markdown fallback part. The third value is the
    extraction's partial note (counts only: OCR pages skipped, backend) or
    None for a complete document.
    """
    init_fields = _secured_init_fields_from_document(document)
    identifier = str(document.get("doc_id") or document.get("path") or "unknown")
    b64 = document.get("content_base64")
    ext = (document.get("type") or document.get("extension") or "").strip().lower().lstrip(".")

    if b64 and ext:
        try:
            from knovas_extract_upload import extract_parts_from_base64
        except ImportError:
            extract_parts_from_base64 = None  # type: ignore[misc,assignment]
        else:
            try:
                use_ocr: bool | str = "auto"
                ocr_language = "deu+eng"
                try:
                    cfg = get_config()
                    use_ocr = "auto" if cfg.get_bool("advanced.extraction.use_ocr", True) else False
                    ocr_language = str(cfg.get("advanced.extraction.ocr_language") or ocr_language)
                except Exception:
                    pass
                extracted = extract_parts_from_base64(
                    str(b64),
                    ext,
                    pointer=identifier,
                    path=str(init_fields.get("path") or identifier),
                    use_ocr=use_ocr,
                    ocr_language=ocr_language,
                )
                if extracted.parts:
                    return extracted.parts, init_fields, extracted.partial
            except Exception as exc:
                logger.warning("Secured single-doc extract failed for %s: %s", identifier, exc)

    path_line = init_fields.get("path") or identifier
    lines = [path_line]
    if document.get("akten_id"):
        lines.append(f"Akte: {document.get('akten_id')}")
    if document.get("doc_type"):
        lines.append(f"Typ: {document.get('doc_type')}")
    snippet = "\n".join(lines)
    parts = enrich_transmit_parts_with_location([{"snippet": snippet}], full_text=snippet)
    return parts, init_fields, None


_MAX_TABLES_PER_PART = 50
_MAX_TABLE_COLUMNS = 64
_MAX_TABLE_ROWS = 5000
_MAX_CELL_CHARS = 1024
_MAX_HEADER_CHARS = 512
_MAX_TABLE_HINT_CHARS = 128
_MAX_TABLE_TITLE_CHARS = 512


def _validate_and_normalize_tables(tables: Any) -> List[Dict[str, Any]]:
    """Normalize structured tables for POST /secured/transmit_document_part."""
    if not tables:
        return []
    if not isinstance(tables, list):
        raise ValueError("tables must be a list")
    if len(tables) > _MAX_TABLES_PER_PART:
        raise ValueError(f"tables exceeds max {_MAX_TABLES_PER_PART} per part")

    normalized: List[Dict[str, Any]] = []
    allowed_keys = frozenset(
        {"client_table_hint", "headers", "rows", "title", "page", "bbox"}
    )
    for idx, raw in enumerate(tables):
        if not isinstance(raw, dict):
            raise ValueError(f"tables[{idx}] must be an object")
        unknown = set(raw.keys()) - allowed_keys
        if unknown:
            raise ValueError(f"tables[{idx}] has unknown keys: {sorted(unknown)}")

        hint = str(raw.get("client_table_hint") or "").strip()
        if not hint or len(hint) > _MAX_TABLE_HINT_CHARS:
            raise ValueError(f"tables[{idx}].client_table_hint must be 1–{_MAX_TABLE_HINT_CHARS} chars")

        headers_raw = raw.get("headers")
        if not isinstance(headers_raw, list) or not headers_raw:
            raise ValueError(f"tables[{idx}].headers must be a non-empty array")
        if len(headers_raw) > _MAX_TABLE_COLUMNS:
            raise ValueError(f"tables[{idx}].headers exceeds {_MAX_TABLE_COLUMNS} columns")
        headers = []
        for col_i, h in enumerate(headers_raw):
            hs = str(h)
            if len(hs) > _MAX_HEADER_CHARS:
                raise ValueError(f"tables[{idx}].headers[{col_i}] exceeds {_MAX_HEADER_CHARS} chars")
            headers.append(hs)

        rows_raw = raw.get("rows")
        if not isinstance(rows_raw, list):
            raise ValueError(f"tables[{idx}].rows must be an array")
        if len(rows_raw) > _MAX_TABLE_ROWS:
            raise ValueError(f"tables[{idx}].rows exceeds {_MAX_TABLE_ROWS} rows")
        rows: List[List[str]] = []
        col_count = len(headers)
        for row_i, row in enumerate(rows_raw):
            if not isinstance(row, list):
                raise ValueError(f"tables[{idx}].rows[{row_i}] must be an array")
            if len(row) != col_count:
                raise ValueError(
                    f"tables[{idx}].rows[{row_i}] must have {col_count} cells (got {len(row)})"
                )
            cells = []
            for cell_i, cell in enumerate(row):
                cs = str(cell)
                if len(cs) > _MAX_CELL_CHARS:
                    raise ValueError(
                        f"tables[{idx}].rows[{row_i}][{cell_i}] exceeds {_MAX_CELL_CHARS} chars"
                    )
                cells.append(cs)
            rows.append(cells)

        table: Dict[str, Any] = {
            "client_table_hint": hint,
            "headers": headers,
            "rows": rows,
        }
        title = raw.get("title")
        if title is not None:
            ts = str(title).strip()
            if ts:
                if len(ts) > _MAX_TABLE_TITLE_CHARS:
                    raise ValueError(f"tables[{idx}].title exceeds {_MAX_TABLE_TITLE_CHARS} chars")
                table["title"] = ts
        page = raw.get("page")
        if page is not None:
            page_i = int(page)
            if page_i < 1 or page_i > 100000:
                raise ValueError(f"tables[{idx}].page must be 1–100000")
            table["page"] = page_i
        bbox = raw.get("bbox")
        if bbox is not None:
            if not isinstance(bbox, list) or len(bbox) != 4:
                raise ValueError(f"tables[{idx}].bbox must be [x0, y0, x1, y1]")
            table["bbox"] = [float(bbox[i]) for i in range(4)]
        normalized.append(table)
    return normalized


def _secured_transmit_part_payload(
    transmission_key_id: str,
    part_number: int,
    part: Dict[str, Any],
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "key": transmission_key_id,
        "snippet": part["snippet"],
        "part_number": part_number,
    }
    for field in ("page_number", "sentence_number"):
        val = part.get(field)
        if val is None:
            continue
        try:
            num = int(val)
            if num >= 1:
                payload[field] = num
        except (TypeError, ValueError):
            pass
    if part.get("tables"):
        payload["tables"] = _validate_and_normalize_tables(part["tables"])
    return payload


def _coerce_location_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
        try:
            as_float = float(s)
            if as_float == int(as_float):
                return int(as_float)
        except ValueError:
            pass
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _location_from_mapping(data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract page_number / sentence_number from assorted Knovas API field names."""
    if not isinstance(data, dict):
        return {}
    sources: List[Dict[str, Any]] = [data]
    for nest_key in ("location", "metadata", "meta", "properties", "best_chunk", "chunk"):
        nested = data.get(nest_key)
        if isinstance(nested, dict):
            sources.append(nested)
    page_keys = (
        "page_number",
        "pageNumber",
        "PageNumber",
        "page",
        "Page",
        "page_num",
        "pageNum",
    )
    sent_keys = (
        "sentence_number",
        "sentenceNumber",
        "SentenceNumber",
        "sentence",
        "Sentence",
        "sent_num",
        "sentenceNum",
        "line_number",
        "lineNumber",
    )
    # Das Ende des Chunks, den die Suche bewertet hat. Knovas schickt es mit und
    # garantiert es: fehlt es an einem alt geschriebenen Chunk, setzt der Server
    # den Startsatz ein. Damit ist bekannt, ueber welche Saetze der Treffer
    # ueberhaupt geht -- die Fundstelle steht irgendwo darin, nicht
    # zwangslaeufig im ersten Satz.
    sent_end_keys = (
        "sentence_number_end",
        "sentenceNumberEnd",
        "SentenceNumberEnd",
        "sentence_end",
        "sentenceEnd",
    )
    out: Dict[str, Any] = {}
    for src in sources:
        if out.get("page_number") is None:
            for key in page_keys:
                page = _coerce_location_int(src.get(key))
                if page is not None:
                    out["page_number"] = page
                    break
        if out.get("sentence_number") is None:
            for key in sent_keys:
                sent = _coerce_location_int(src.get(key))
                if sent is not None:
                    out["sentence_number"] = sent
                    break
        if out.get("sentence_number_end") is None:
            for key in sent_end_keys:
                end = _coerce_location_int(src.get(key))
                if end is not None:
                    out["sentence_number_end"] = end
                    break
    return out


def _score_fields_from_mapping(data: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in ("cosine_similarity", "cosine_distance"):
        val = data.get(key)
        if val is None and key.startswith("cosine"):
            camel = "cosineSimilarity" if key == "cosine_similarity" else "cosineDistance"
            val = data.get(camel)
        if val is not None:
            out[key] = val
    return out


def _coalesce_secured_query_keys(item: Dict[str, Any]) -> Dict[str, Any]:
    """Map PascalCase / camelCase Knovas API keys to snake_case fields we parse."""
    merged = dict(item)
    for canonical, aliases in (
        ("pointer", ("pointer", "Pointer", "identifier", "Identifier")),
        ("top_chunks", ("top_chunks", "topChunks", "TopChunks")),
        ("page_number", ("page_number", "pageNumber", "PageNumber", "page", "Page")),
        ("sentence_number", ("sentence_number", "sentenceNumber", "SentenceNumber", "sentence", "Sentence")),
        ("cosine_similarity", ("cosine_similarity", "cosineSimilarity", "CosineSimilarity")),
        ("cosine_distance", ("cosine_distance", "cosineDistance", "CosineDistance")),
        ("document_uuid", ("document_uuid", "documentUuid", "DocumentUuid")),
        ("ingested_summary", ("ingested_summary", "ingestedSummary", "IngestedSummary")),
    ):
        if merged.get(canonical) is not None:
            continue
        for alias in aliases:
            if alias in merged and merged[alias] is not None:
                merged[canonical] = merged[alias]
                break
    return merged


def _prepare_secured_query_hit(item: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize secured-query hit keys before merge (camelCase, nested location)."""
    merged = _coalesce_secured_query_keys(item)
    if not isinstance(merged.get("top_chunks"), list) and isinstance(merged.get("topChunks"), list):
        merged["top_chunks"] = merged["topChunks"]
    loc = _location_from_mapping(merged)
    for key, val in loc.items():
        if merged.get(key) is None:
            merged[key] = val
    return merged


def _first_top_chunk(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Secured query hits often nest match location and scores under top_chunks[0]."""
    chunks = item.get("top_chunks")
    if not isinstance(chunks, list):
        chunks = item.get("topChunks")
    if not isinstance(chunks, list) or not chunks:
        return None
    first = chunks[0]
    return first if isinstance(first, dict) else None


def _normalize_top_chunks(chunks: Any) -> List[Dict[str, Any]]:
    """Knovas /secured/query: top_chunks holds extra match locations (no chunk text)."""
    if not isinstance(chunks, list):
        return []
    out: List[Dict[str, Any]] = []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        normalized = _coalesce_secured_query_keys(chunk)
        row = _location_from_mapping(normalized)
        row.update(_score_fields_from_mapping(normalized))
        if row:
            out.append(row)
    return out


def _merge_secured_query_hit(item: Dict[str, Any]) -> Dict[str, Any]:
    """
    Flatten Knovas /secured/query result rows: copy top_chunks[0] score/location
    fields when top-level values are missing. Chunk text is never in the API payload.
    """
    merged = dict(item)
    tc = _first_top_chunk(merged)
    if not tc:
        return merged

    def _is_empty(val: Any) -> bool:
        if val is None:
            return True
        if isinstance(val, str) and not val.strip():
            return True
        return False

    for key, val in _location_from_mapping(tc).items():
        if _is_empty(merged.get(key)):
            merged[key] = val

    for key in (
        "cosine_distance",
        "cosineSimilarity",
        "cosineDistance",
        "final_score",
        "FinalScore",
        "ingested_summary",
        "ingestedSummary",
    ):
        if not _is_empty(merged.get(key)):
            continue
        val = tc.get(key)
        if not _is_empty(val):
            merged[key] = val
    return merged


def _primary_location_from_hit(
    item: Dict[str, Any],
    top_chunks: List[Dict[str, Any]],
) -> Tuple[Optional[int], Optional[int]]:
    loc = _location_from_mapping(item)
    page_number = loc.get("page_number")
    if page_number is None:
        page_number = _coerce_location_int(item.get("page"))
    sentence_number = loc.get("sentence_number")
    if top_chunks:
        primary = top_chunks[0]
        if page_number is None:
            page_number = primary.get("page_number")
        if sentence_number is None:
            sentence_number = primary.get("sentence_number")
    return page_number, sentence_number


def _secured_query_hit_to_row(item: Dict[str, Any]) -> Dict[str, Any]:
    """Map one /secured/query results[] entry to a docbridge search result row."""
    item = _merge_secured_query_hit(_prepare_secured_query_hit(item))
    pointer = item.get("pointer") or item.get("identifier") or ""
    top_chunks = _normalize_top_chunks(
        item.get("top_chunks") if isinstance(item.get("top_chunks"), list) else item.get("topChunks")
    )
    page_number, sentence_number = _primary_location_from_hit(item, top_chunks)
    document_date = _document_date_from_hit(item)
    cos_sim = item.get("cosine_similarity")
    if cos_sim is None:
        cos_sim = item.get("cosineSimilarity")
    cos_dist = item.get("cosine_distance")
    if cos_dist is None:
        cos_dist = item.get("cosineDistance")
    row: Dict[str, Any] = {
        "doc_id": pointer,
        "path": pointer,
        "score": _extract_semantix_query_similarity(item),
        "title": _display_title_for_hit(pointer, item.get("title")),
        "source": "semantix",
        "page_number": page_number,
        "page": page_number,
        "sentence_number": sentence_number,
        "cosine_similarity": cos_sim,
        "cosine_distance": cos_dist,
        "document_date": document_date,
        "date": document_date,
    }
    fs = item.get("final_score")
    if fs is None:
        fs = item.get("FinalScore")
    if fs is not None:
        row["final_score"] = fs
    summary = _ingested_summary_from_hit(item)
    if summary:
        row["ingested_summary"] = summary
    doc_uuid = item.get("document_uuid")
    if doc_uuid:
        row["document_uuid"] = str(doc_uuid)
    for url_key in ("web_url", "webUrl", "external_url"):
        url_val = item.get(url_key)
        if url_val and _is_http_url(str(url_val)):
            row["external_url"] = str(url_val).strip()
            break
    if top_chunks:
        row["top_chunks"] = top_chunks
    # Document fields (only on a request that asked for them). Copied as
    # Knovas sent them: a result shows fields only when the server returned
    # them (H4), and a values title replaces the file-name stem only when it
    # is a real title (doc_fields_view.title_from_values).
    fields = item.get("fields")
    if isinstance(fields, dict):
        row["fields"] = fields
        row["title"], row["title_from_values"] = _doc_fields_display_title(
            pointer, item.get("title"), fields.get("title"))
    for key in ("relevance_tier", "score_mode"):
        if isinstance(item.get(key), str):
            row[key] = item[key]
    return row


class KnowledgeGraphDisabled(RuntimeError):
    """Der Wissensgraph ist fuer dieses Deployment nicht aktiviert.

    Die API antwortet auf jede /secured/graph/*-Route mit 404 und
    error_code 'knowledge_graph_disabled' (siehe Knowledge_Graph_API.md).
    """


class GraphError(Exception):
    """A Knowledge Graph API call failed in a way the caller can act on.

    404 is deliberately NOT raised: an unknown or foreign id is the API's
    documented answer for "not yours", and every caller already treats None as
    that. What callers cannot currently distinguish is a 422 they should show
    the user from a 503 that means "retry once the operator finishes", which is
    what error_code carries.
    """

    def __init__(self, status: int, error_code: Optional[str], message: str,
                 *, details: Optional[Dict[str, Any]] = None):
        super().__init__(f"{status} {error_code or ''}: {message}".strip())
        self.status = status
        self.error_code = error_code
        self.message = message
        # Only what says WHERE the request went wrong (a JSON path, field
        # keys, a version) -- never anything that could carry a value.
        self.details = _error_details(details)


def _error_details(body: Any) -> Dict[str, Any]:
    """The parts of a Knovas error body a caller may act on.

    Document-fields errors name a JSON path (``set.doc_type[0]``), registry
    keys (``suggest``, ``candidates``), the current version, or per-key
    ``errors[{path, code}]``. The server never echoes a value (DF/errors.py);
    this whitelist keeps it that way on this side too, whatever arrives.
    """
    if not isinstance(body, dict):
        return {}
    out: Dict[str, Any] = {}
    path = body.get("path")
    if isinstance(path, str) and path:
        out["path"] = path[:200]
    for key in ("suggest", "candidates"):
        value = body.get(key)
        if isinstance(value, list):
            kept = [v for v in value if isinstance(v, str)]
            if kept:
                out[key] = kept
        elif key == "suggest" and isinstance(value, dict):
            # The init echo's form: {sent key: [registry keys]}.
            out[key] = {
                str(k): [v for v in vs if isinstance(v, str)]
                for k, vs in value.items() if isinstance(vs, list)
            }
    version = body.get("current_version")
    if isinstance(version, int) and not isinstance(version, bool):
        out["current_version"] = version
    errors = body.get("errors")
    if isinstance(errors, list):
        kept_errors = [
            {k: e[k] for k in ("path", "code") if isinstance(e.get(k), str)}
            for e in errors if isinstance(e, dict)
        ]
        kept_errors = [e for e in kept_errors if e]
        if kept_errors:
            out["errors"] = kept_errors
    return out


class DocFieldsUnavailable(RuntimeError):
    """Document fields are off for this tenant, or Knovas predates them.

    Every /secured/graph/doc-* route then answers 404 ``HTTP_404``, the same
    bytes as an unknown route (doc_fields_api.py:317-349). Distinct from
    DocFieldsError because the caller's answer is different: hide the
    feature (and tell the capability cache), rather than show an error.
    """

    def __init__(self, message: str = "Document fields are not enabled at Knovas",
                 status: int = 404, error_code: Optional[str] = "HTTP_404"):
        super().__init__(message)
        self.status = status
        self.error_code = error_code


class DocFieldsError(GraphError):
    """A document-fields call failed with an answer the caller can map.

    ``error_code`` is the server's code (``version_conflict``,
    ``unknown_field``, ...). Two codes are made on this side, so a caller
    never has to catch transport exceptions as well: ``transport_error``
    (status 503, no answer at all) and ``invalid_response`` (status 502, a
    2xx without a JSON object).
    """


class QueryRejected(Exception):
    """/secured/query refused a request that carried ``where`` or
    ``return_fields`` with a document-fields error code.

    Raised only for such requests. A query without either key fails exactly
    as it always has (HTTPError), so unfiltered search keeps today's errors.
    """

    def __init__(self, status: int, error_code: Optional[str],
                 details: Optional[Dict[str, Any]] = None):
        super().__init__(f"{status} {error_code or ''}".strip())
        self.status = status
        self.error_code = error_code
        self.details = _error_details(details)


# ── The tenant purge's answers (SS-1099, SS-1166) ──────────────────────────
#
# DELETE /secured/delete_all_documents may wait up to 20 s for the tenant's
# uploads in flight before it deletes anything (TENANT_PURGE_STORE_WAIT_SECONDS
# at Knovas), then resets the search index and deletes the database rows and
# Redis keys, each step with retries. The read timeout leaves 130 s for that
# deletion. The limit that matters is nginx's: every nginx in front of
# docbridge-web answers 504 after proxy_read_timeout (180 s) while the request
# thread goes on (gunicorn's gthread worker does not end a long request, so
# DOCBRIDGE_WEB_TIMEOUT is not that limit). The console answers with a redirect
# right after the call (Post/Redirect/Get), so connect + read + a few seconds
# must end before 180 s: MAX_PURGE_READ_TIMEOUT_SECONDS caps the setting
# (tests/test_web_timeouts.py pins the sum against every nginx conf).
PURGE_CONNECT_TIMEOUT_SECONDS = 10
DEFAULT_PURGE_READ_TIMEOUT_SECONDS = 150
# Below this the purge would time out during Knovas's 20 s wait alone.
MIN_PURGE_READ_TIMEOUT_SECONDS = 30
# 10 s connect + 160 s read + 10 s for the audit entries and the redirect.
MAX_PURGE_READ_TIMEOUT_SECONDS = 160
# Retry-After when Knovas sends none (or a date): the purge's own longer wait.
_PURGE_BUSY_DEFAULT_RETRY_AFTER = 60
_PURGE_BUSY_MAX_RETRY_AFTER = 3600
# failed_steps as the console may show and keep them: strings, capped.
PURGE_STEP_UNKNOWN = "unbekannt"
_PURGE_STEP_MAX_CHARS = 100
_PURGE_STEPS_MAX = 50


class TenantPurgeError(Exception):
    """The purge did not report every step done.

    Only 200 means that every step succeeded (Secure_API.md). Each subclass is
    one answer the console must tell apart, and ``documents_removed`` is the
    fact it must not get wrong: True -- the documents are gone from search
    although the call failed; False -- nothing was deleted, and that is known;
    None -- not known. ``message`` is Knovas's own text (or the transport
    error's), for the log; Knovas's names step categories, never a document.
    """

    documents_removed: Optional[bool] = False

    def __init__(self, message: str, *, status: Optional[int] = None,
                 error_code: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.error_code = error_code


class TenantPurgeIncomplete(TenantPurgeError):
    """The purge passed its point of no return and did not finish.

    500 ``TENANT_PURGE_INCOMPLETE``, any other error whose body says
    ``documents_removed: true``, or a 200 from a Knovas before SS-1099 with -1
    for a table. ``failed_steps`` are the categories still holding records
    (``document_records``, ``document_fields``, ``knowledge_graph_links``,
    ``source_links``, ``change_sets``, ``uploads``, ``summaries``,
    ``search_index``; ``postgres:<table>`` from an older Knovas), never
    empty: ``unbekannt`` stands for what Knovas did not name.
    ``documents_removed`` is the body's when it says, else True. Running the
    purge again is safe, finishes it, and also deletes what was uploaded
    since."""

    documents_removed = True

    def __init__(self, message: str, failed_steps: List[str], *,
                 status: Optional[int] = 500,
                 error_code: Optional[str] = "TENANT_PURGE_INCOMPLETE",
                 documents_removed: bool = True):
        super().__init__(message, status=status, error_code=error_code)
        self.failed_steps = list(failed_steps) or [PURGE_STEP_UNKNOWN]
        self.documents_removed = documents_removed


class TenantPurgeBusy(TenantPurgeError):
    """503 ``TENANT_PURGE_BUSY``: this request stopped before deleting
    anything -- uploads of the tenant were still being stored, Knovas could
    not hold uploads back, or another purge of the tenant is running (and may
    be deleting). Retry after ``retry_after`` seconds."""

    documents_removed = False

    def __init__(self, message: str, retry_after: int, *, status: Optional[int] = 503,
                 error_code: Optional[str] = "TENANT_PURGE_BUSY"):
        super().__init__(message, status=status, error_code=error_code)
        self.retry_after = retry_after


class TenantPurgeFailed(TenantPurgeError):
    """Nothing was deleted, and that is known: an answer that says so
    (``documents_removed: false``, or a 4xx such as a refused confirmation or
    429), or a request that provably never left (no connection, a server
    certificate that failed verification, no principal to sign it with).
    ``status`` is None when no answer came."""

    documents_removed = False


class TenantPurgeOutcomeOpen(TenantPurgeError):
    """Whether the purge ran is not known; only the inventory tells.

    ``reason`` is ``no_answer`` -- the read timed out (``timeout_seconds``),
    the connection broke after the request may have gone out, or something in
    front of Knovas answered for it (a 5xx, 2xx other than 200, or 3xx
    without a Knovas ``error_code``) -- or ``error_answer``: Knovas answered
    with an error that does not say what was removed (an older Knovas's
    ``INTERNAL_ERROR``, which may follow a deleted search index). Running the
    purge again is safe."""

    documents_removed = None

    def __init__(self, message: str, *, reason: str, status: Optional[int] = None,
                 error_code: Optional[str] = None,
                 timeout_seconds: Optional[float] = None):
        super().__init__(message, status=status, error_code=error_code)
        self.reason = reason
        self.timeout_seconds = timeout_seconds


def _purge_retry_after(response) -> int:
    """``Retry-After`` in seconds, as Knovas sends it (an integer); a date or
    garbage reads as the default, and an hour is the most it says."""
    raw = str(response.headers.get("Retry-After") or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return _PURGE_BUSY_DEFAULT_RETRY_AFTER
    return min(int(raw), _PURGE_BUSY_MAX_RETRY_AFTER)


def _purge_steps(raw: Any) -> List[str]:
    """``failed_steps`` as a list of strings, never empty.

    Only a list of strings is a list of steps. A bare string, an object or a
    blank is something Knovas did not name, and stays visible as
    ``unbekannt`` rather than vanishing: an empty list would read as "nothing
    left to do".
    """
    if not isinstance(raw, list):
        return [PURGE_STEP_UNKNOWN]
    steps: List[str] = []
    unnamed = not raw
    for item in raw:
        name = item.strip()[:_PURGE_STEP_MAX_CHARS] if isinstance(item, str) else ""
        if not name:
            unnamed = True
        elif name not in steps:
            steps.append(name)
    if unnamed:
        return steps[:_PURGE_STEPS_MAX - 1] + [PURGE_STEP_UNKNOWN]
    return steps[:_PURGE_STEPS_MAX]


def _purge_body(response) -> Dict[str, Any]:
    """The answer's JSON object, or {} when there is none or it cannot be read."""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - a body cut, stalled or not JSON is no body
        return {}
    return body if isinstance(body, dict) else {}


def _tenant_purge_error(response) -> TenantPurgeError:
    """The TenantPurgeError an answer other than 200 stands for.

    In this order: Knovas's own two codes, each with its status; then the
    body's ``documents_removed`` when it says (true: the documents are gone;
    false: nothing was deleted); then a 4xx, which never deletes; and
    everything else -- a 5xx, a 2xx or a 3xx -- leaves the outcome open: an
    older Knovas sends no ``documents_removed``, and its INTERNAL_ERROR can
    follow a deleted search index.
    """
    if response is None:
        return TenantPurgeOutcomeOpen("HTTP error without a response", reason="no_answer")
    status = response.status_code
    body = _purge_body(response)
    code = body.get("error_code") if isinstance(body.get("error_code"), str) else None
    removed = body.get("documents_removed")
    removed = removed if isinstance(removed, bool) else None
    message = str(body.get("error") or body.get("message") or f"HTTP {status}")[:600]
    if status == 500 and code == "TENANT_PURGE_INCOMPLETE":
        return TenantPurgeIncomplete(message, _purge_steps(body.get("failed_steps")),
                                     status=status, error_code=code,
                                     documents_removed=removed is not False)
    if status == 503 and code == "TENANT_PURGE_BUSY":
        return TenantPurgeBusy(message, _purge_retry_after(response),
                               status=status, error_code=code)
    if removed is True:
        return TenantPurgeIncomplete(message, _purge_steps(body.get("failed_steps")),
                                     status=status, error_code=code)
    if removed is False or 400 <= status < 500:
        return TenantPurgeFailed(message, status=status, error_code=code)
    return TenantPurgeOutcomeOpen(message, reason="error_answer" if code else "no_answer",
                                  status=status, error_code=code)


def _failed_tables_in_success(body: Any) -> List[str]:
    """The steps a 200 from a Knovas before SS-1099 reports as failed.

    That version answered 200 "All documents deleted successfully" with -1 in
    ``postgres_rows_deleted`` for a table it could not purge (FND-0266).
    """
    rows = body.get("postgres_rows_deleted") if isinstance(body, dict) else None
    if not isinstance(rows, dict):
        return []
    return [
        f"postgres:{table}" for table, count in rows.items()
        if isinstance(count, int) and not isinstance(count, bool) and count < 0
    ]


# MaxRetryError reasons that mean no connection was made: refused, no name, no
# route, connect timed out (NewConnectionError and NameResolutionError are
# ConnectTimeoutError subclasses in urllib3 2), or no proxy.
_NOT_CONNECTED = (urllib3.exceptions.ConnectTimeoutError, urllib3.exceptions.ProxyError)


def _never_sent(exc: BaseException) -> bool:
    """Whether ``exc`` proves that the purge request never left.

    Only these do: a connect timeout; a MaxRetryError from a connect failure;
    a server certificate that failed verification (the handshake ends before
    a byte of the request is written); a URL requests refused to prepare; and
    PermissionError, which _with_principal raises before sending when nobody
    is signed in. Anything else -- a dropped or reset connection, a read
    timeout, any other TLS error (an alert or EOF read after the request was
    written), an unknown exception -- may have reached Knovas.
    """
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, (requests.exceptions.ConnectTimeout, requests.exceptions.MissingSchema,
                        requests.exceptions.InvalidSchema, requests.exceptions.InvalidURL)):
        return True
    if not isinstance(exc, requests.exceptions.ConnectionError) or not exc.args:
        return False
    cause = exc.args[0]
    if not isinstance(cause, urllib3.exceptions.MaxRetryError):
        return False
    reason = cause.reason
    if isinstance(reason, _NOT_CONNECTED):
        return True
    if isinstance(reason, urllib3.exceptions.SSLError):
        inner = reason.args[0] if reason.args else None
        return isinstance(inner, ssl.SSLCertVerificationError)
    return False


# Error codes of the document-fields feature (DF/errors.py, the contract's
# error catalogue). A query error with one of these is about ``where`` or
# ``return_fields``; anything else is an ordinary query failure.
DOC_FIELDS_ERROR_CODES = frozenset({
    "invalid_fields", "fields_too_large", "ambiguous_field", "unknown_field",
    "invalid_value", "type_mismatch", "checksum_failed", "restricted_identifier",
    "key_looks_personal", "ambiguous_date", "ambiguous_number", "unresolved_entity",
    "ambiguous_entity",
    "if_version_required", "invalid_field_definition", "where_unsupported",
    "where_too_complex", "invalid_cursor", "change_not_authorized",
    "registry_write_requires_full_clearance", "version_conflict",
    "anchor_quarantined", "field_key_exists", "field_cap_reached",
    "field_type_locked", "doc_fields_unavailable", "doc_fields_ingest_unavailable",
    "where_unavailable", "where_requires_calibration", "pack_not_found",
})


def _is_doc_fields_code(code: Any) -> bool:
    return isinstance(code, str) and (
        code in DOC_FIELDS_ERROR_CODES or code.startswith("doc_fields_")
    )


def _query_rejection(exc: requests.exceptions.HTTPError, *,
                     where_sent: bool) -> Optional[QueryRejected]:
    """The QueryRejected an HTTPError on a doc-fields query stands for."""
    response = getattr(exc, "response", None)
    if response is None:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    code = body.get("error_code")
    # A query with ``where`` is always relevance-gated (QP:1085-1096), so a
    # missing relevance calibration is part of what ``where`` asked for.
    if _is_doc_fields_code(code) or (where_sent and code == "relevance_mode_calibration_missing"):
        return QueryRejected(response.status_code, code, body)
    return None


# The most auto_scope node ids kept: the server's own bound on a scope
# (query_scope.MAX_SCOPE_IDS).
_AUTO_SCOPE_IDS_MAX = 200


def _auto_scope_echo(block: Dict[str, Any]) -> Dict[str, Any]:
    """``auto_scope`` as the Platform keeps it (spec F3): whether Knovas ran
    the search inside the nodes it recognised in the question (``applied``)
    or found nothing there and searched everything (``fallback``), and the
    node ids -- the detected ones first, then the rest of the scope, each
    once. Identifier ids, channels and scores stay behind: nothing on the
    page uses them. ``detections`` and ``node_ids`` count only as lists: a
    string is not one id per character, nor an object its keys."""
    detections, node_ids = block.get("detections"), block.get("node_ids")
    ids: List[str] = []
    for detection in detections if isinstance(detections, list) else ():
        if isinstance(detection, dict) and isinstance(detection.get("node_id"), str):
            ids.append(detection["node_id"])
    if isinstance(node_ids, list):
        ids.extend(i for i in node_ids if isinstance(i, str))
    unique = [i for i in dict.fromkeys(ids) if i][:_AUTO_SCOPE_IDS_MAX]
    return {"applied": block.get("applied") is True, "fallback": block.get("fallback") is True,
            "node_ids": unique}


def _secured_query_honesty(result: Dict[str, Any]) -> Dict[str, Any]:
    """What /secured/query says about how far its answer can be trusted.

    The scalars are always present (None from a server that predates them),
    so a caller reads one shape. ``where`` and ``return_fields`` appear only
    when Knovas echoed them: their absence means "not filtered" (H2);
    ``auto_scope`` (node ids only) when Knovas narrowed the search by a name.
    """
    meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}

    def _flag(value: Any) -> Optional[bool]:
        return value if isinstance(value, bool) else None

    reason = result.get("no_results_reason")
    out: Dict[str, Any] = {
        "no_strong_matches": _flag(result.get("no_strong_matches")),
        "no_results_reason": reason if isinstance(reason, str) else None,
        "relevance_gate_applied": _flag(result.get("relevance_gate_applied")),
        "degraded_to_bm25": _flag(meta.get("degraded_to_bm25")),
    }
    where = result.get("where")
    if isinstance(where, dict):
        out["where"] = {k: where[k] for k in ("applied", "clauses", "resolved", "may_be_partial")
                        if k in where}
    return_fields = result.get("return_fields")
    if isinstance(return_fields, dict):
        out["return_fields"] = {"applied": return_fields.get("applied")}
    auto_scope = result.get("auto_scope")
    if isinstance(auto_scope, dict):
        out["auto_scope"] = _auto_scope_echo(auto_scope)
    return out


def _doc_fields_body(payload: Any) -> Dict[str, Any]:
    """A doc-fields answer without the envelope's ``status`` / ``message``."""
    if not isinstance(payload, dict):
        return {}
    return {k: v for k, v in payload.items() if k not in ("status", "message")}


def _classify_doc_fields_probe(response: Any) -> str:
    """off / values / filters / unknown from the probe's answer (spec 2.2)."""
    status = getattr(response, "status_code", 0)
    try:
        body = response.json()
    except ValueError:
        body = None
    code = body.get("error_code") if isinstance(body, dict) else None
    if status == 404:
        # NOT_FOUND / pack_not_found are answers of a LIVE route; every other
        # 404 -- HTTP_404, knowledge_graph_disabled, a non-JSON page from an
        # old server or a proxy -- means the feature is not there.
        return "unknown" if code in ("NOT_FOUND", "pack_not_found") else "off"
    if status == 400 and code == "where_unsupported":
        return "values"
    if status == 400 and code == "invalid_value" and body.get("path") == "where":
        return "filters"
    return "unknown"


def _graph_payload_list(payload: Any, *candidate_keys: str,
                        strict: bool = False) -> List[Dict[str, Any]]:
    """Liste aus einer flachen Envelope ziehen.

    Die Graph-Spezifikation nennt die Schluesselnamen der Listen-Antworten
    nicht. Deshalb erst die plausiblen Namen probieren, dann auf die erste
    Liste im Objekt zurueckfallen - tolerant statt zu raten und zu brechen.

    strict=True schaltet den Rueckfall ab. Fuer eine Antwort, die mehr als eine
    Liste enthalten kann, ist Raten kein Entgegenkommen: gaebe eine Antwort mit
    nur "edges" ihre Kanten als Nachbarn aus, waeren das erfundene Knoten.
    """
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in candidate_keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    if strict:
        return []
    for key, value in payload.items():
        if key in ('status', 'message') or not isinstance(value, list):
            continue
        return [item for item in value if isinstance(item, dict)]
    return []


# The field that carries a person across the mTLS boundary. KnowledgeBase reads
# this exact name from the JSON body (services/rbac/assertion.py, ASSERTION_FIELD).
# A cross-repo wire contract with no shared import: renaming either side is a
# silent break that surfaces as "search returns nothing" on a BROKERED tenant.
ASSERTION_FIELD = "principal_assertion"

# /secured/query refuses a limit above 50 with 422 (QP:91-103).
_SECURED_QUERY_MAX_LIMIT = 50
# POST /secured/graph/doc-values/find caps its page at 200
# (DOC_FIELDS_FIND_MAX_LIMIT); a larger limit would only be cut down there.
_DOC_FIELDS_FIND_MAX_LIMIT = 200


def flatten_access_groups(nodes: List[Any]) -> List[Dict[str, Any]]:
    """Lift nested ``children`` into a flat list the console can iterate.

    GET /secured/access_groups returns the tenant group *tree*. Creating a
    group with a parent stores it under that node. Every screen that does
    ``for g in groups`` would otherwise show only the roots.
    """

    def walk(items: List[Any], parent_id: Optional[str] = None) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for node in items or []:
            if not isinstance(node, dict):
                continue
            item = dict(node)
            children = item.pop("children", None) or []
            gid = item.get("group_id")
            if parent_id and not item.get("parent_id"):
                item["parent_id"] = parent_id
            out.append(item)
            out.extend(walk(children, str(gid) if gid else parent_id))
        return out

    # One entry per group. The walk appends every node it reaches, so a group
    # reachable at more than one place in the returned tree came back two or
    # three times -- as two or three identical checkboxes in the console, and
    # then as a repeated id in the posted form, which the sync-request schema
    # rejects outright ("access_groups ... has non-unique elements"). The first
    # occurrence is the shallowest, which is where it reads best in a flat list.
    seen: set = set()
    flat = []
    for item in walk(nodes):
        gid = str(item.get("group_id") or "")
        if gid and gid in seen:
            continue
        if gid:
            seen.add(gid)
        flat.append(item)
    names = {
        str(g.get("group_id")): g.get("name")
        for g in flat if g.get("group_id")
    }
    for group in flat:
        pid = group.get("parent_id")
        if pid and names.get(str(pid)):
            group["parent_name"] = names[str(pid)]
    return flat


class KnovasAPIClient:
    """Client for Knovas API operations."""
    
    def __init__(self, config_loader=None):
        """
        Initialize Knovas API client.
        
        Args:
            config_loader: ConfigLoader instance. If None, uses global config.
        """
        self.config = config_loader or get_config()
        # Set by attach_principal_broker() once the identity gate exists. None
        # means a legacy shared-login deployment: bodies go out unsigned.
        self._principal_broker = None
        
        self.base_url = self.config.get('api.base_url', 'http://localhost:5000')
        self.auth_type = self.config.get('api.auth_type', 'bearer')
        self.api_key = self.config.get('api.api_key', '')
        self.use_secured_api = self.config.get_bool('api.use_secured_api', True)
        self.allow_legacy_api_fallback = self.config.get_bool('api.allow_legacy_api_fallback', False)
        self.cert_path = self.config.get('api.cert_path', '')
        self.key_path = self.config.get('api.key_path', '')
        self.ca_cert_path = self.config.get('api.ca_cert_path', '')
        self.mtls_enabled = bool(self.cert_path and self.key_path and self.ca_cert_path)

        # Refuse to present client certificates / run the secured API over a
        # non-TLS connection. If mTLS is configured the base_url MUST be https.
        if self.mtls_enabled and not str(self.base_url).strip().lower().startswith('https://'):
            raise ValueError(
                "mTLS is enabled (client cert/key/CA configured) but base_url is "
                f"not https://: {self.base_url!r}. Refusing to use client "
                "certificates over a non-TLS connection."
            )
        self.customer_id = self.config.get('api.customer_id', '') or os.getenv('SEMANTIX_CUSTOMER_ID', '')
        self.cert_auto_renew_enabled = self.config.get_bool('api.cert_auto_renew_enabled', True)
        self.cert_renew_threshold_days = self.config.get_int('api.cert_renew_threshold_days', 30)
        self.cert_check_interval_seconds = self.config.get_int('api.cert_check_interval_seconds', 3600)
        self.cert_renew_method = (
            (self.config.get('api.cert_renew_method', '') or '').strip().lower()
            or (os.getenv('SEMANTIX_CERT_RENEW_METHOD') or 'csr').strip().lower()
        )
        if self.cert_renew_method not in ('csr', 'legacy'):
            self.cert_renew_method = 'csr'
        self._last_cert_check_at = 0.0
        # Serialize the certificate freshness check / renewal / session swap so
        # concurrent request threads can't race on _last_cert_check_at or _session.
        # Reentrant by necessity, not preference: _ensure_certificate_freshness
        # holds this lock while renewing, and the renewal posts a CSR through
        # _request_no_retry, which calls _ensure_certificate_freshness again. On
        # a plain Lock that nested acquire never returns and the worker thread
        # is gone for good -- at renewal time, months after deployment.
        self._cert_lock = threading.RLock()

        self.endpoints = {
            'full_sync': self.config.get('api.endpoints.full_sync', '/api/docs/full-sync'),
            'new_doc': self.config.get('api.endpoints.new_doc', '/api/docs/new'),
            'search': self.config.get('api.endpoints.search', '/api/search'),
            'health': self.config.get('api.endpoints.health', '/secured/health'),
            'init_transmission': self.config.get('api.endpoints.init_transmission', '/secured/init_document_transmission'),
            'transmit_part': self.config.get('api.endpoints.transmit_part', '/secured/transmit_document_part'),
            'query': self.config.get('api.endpoints.query', '/secured/query'),
            'generate_certificate': self.config.get('api.endpoints.generate_certificate', '/secured/generate_certificate'),
            'sign_certificate': self.config.get(
                'api.endpoints.sign_certificate', '/secured/sign_certificate'
            ),
            'delete_information_object': self.config.get(
                'api.endpoints.delete_information_object', '/secured/delete_information_object'
            ),
        }
        
        self.retry_attempts = self.config.get_int('api.rate_limit.retry_attempts', 3)
        self.retry_backoff = self.config.get_int('api.rate_limit.retry_backoff', 2)
        self.requests_per_second = self.config.get_int('api.rate_limit.requests_per_second', 5)
        # Secured search/query can exceed 30s over WAN or on heavy corpora; was hard-coded 30.
        env_timeout = (os.getenv("SEMANTIX_HTTP_READ_TIMEOUT") or "").strip()
        if env_timeout.isdigit():
            self.http_read_timeout = max(5, int(env_timeout))
        else:
            self.http_read_timeout = max(5, self.config.get_int("api.http_read_timeout", 30))
        # The tenant purge alone waits longer (see DEFAULT_PURGE_READ_TIMEOUT_SECONDS).
        env_purge_timeout = (os.getenv("SEMANTIX_PURGE_READ_TIMEOUT") or "").strip()
        if env_purge_timeout.isdigit():
            purge_timeout = int(env_purge_timeout)
        else:
            purge_timeout = self.config.get_int(
                "api.purge_read_timeout", DEFAULT_PURGE_READ_TIMEOUT_SECONDS)
        # Clamped both ways: below the minimum Knovas's own wait would end it,
        # above the maximum nginx answers 504 first.
        self.purge_read_timeout = min(MAX_PURGE_READ_TIMEOUT_SECONDS,
                                      max(MIN_PURGE_READ_TIMEOUT_SECONDS, purge_timeout))

        self._last_request_time = 0
        self._request_interval = 1.0 / self.requests_per_second if self.requests_per_second > 0 else 0
        self._session = self._build_session()

    def _secured_query_request_body(
        self,
        query: Union[str, List[str]],
        limit: Optional[int] = None,
        where: Optional[Dict[str, Any]] = None,
        return_fields: Optional[Union[bool, List[str]]] = None,
    ) -> Dict[str, Any]:
        """The /secured/query body: the keys Knovas reads (1.5.0).

        ``Input`` and ``limit``; ``where`` and ``return_fields`` only when
        given, so a query without them is the body it has always been (D8).
        ``top_k``, ``filters`` and ``encryption_matrix`` are not sent: the
        server reads none of them (spec F7). ``limit`` is clamped to 50: the
        server answers 422 above it (QP:91-103), which made every "Mehr
        laden" past 50 a failed search.
        """
        if isinstance(query, list):
            inputs = [str(q).strip() for q in query if str(q).strip()]
            if not inputs:
                raise ValueError('Input must be a non-empty string or non-empty list of strings')
            body_input: Union[str, List[str]] = inputs if len(inputs) > 1 else inputs[0]
        else:
            q = str(query).strip()
            if not q:
                raise ValueError('Input must be a non-empty string or non-empty list of strings')
            body_input = q
        body: Dict[str, Any] = {'Input': body_input}
        if limit is not None and limit > 0:
            body['limit'] = min(int(limit), _SECURED_QUERY_MAX_LIMIT)
        if where is not None:
            body['where'] = where
        if return_fields is not None:
            body['return_fields'] = return_fields
        return body

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        if self.mtls_enabled:
            session.cert = (self.cert_path, self.key_path)
            session.verify = self.ca_cert_path
        return session

    def _parse_certificate_validity(self) -> Optional[datetime]:
        try:
            with open(self.cert_path, "rb") as f:
                cert = x509.load_pem_x509_certificate(f.read(), default_backend())
            return cert.not_valid_after_utc
        except Exception as exc:
            logger.warning("Could not parse cert expiry: %s", exc)
            return None

    def _extract_customer_id_from_cert(self) -> Optional[str]:
        try:
            with open(self.cert_path, "rb") as f:
                cert = x509.load_pem_x509_certificate(f.read(), default_backend())
            for oid in (NameOID.COMMON_NAME, NameOID.ORGANIZATIONAL_UNIT_NAME):
                attrs = cert.subject.get_attributes_for_oid(oid)
                if attrs:
                    return str(attrs[0].value)
        except Exception:
            return None
        return None

    def _atomic_write(self, path: str, content: str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=str(target.parent), delete=False) as tmp:
            tmp.write(content)
            tmp_name = tmp.name
        os.replace(tmp_name, str(target))

    def _write_temp_pem(self, target_path: str, content: str) -> str:
        """Stage PEM content to a temp file in the target's directory; return its path."""
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(target.parent),
            delete=False,
            suffix=".pem.tmp",
        ) as tmp:
            tmp.write(content)
            return tmp.name

    def _validate_renewed_certificate(self, cert_path: str, key_path: str) -> bool:
        """
        Handshake/health check for a candidate cert/key pair BEFORE installing it.

        Builds a throwaway session using the candidate pair and calls the health
        endpoint. Injectable: tests monkeypatch this to force success/failure.
        """
        session = requests.Session()
        session.cert = (cert_path, key_path)
        if self.ca_cert_path:
            session.verify = self.ca_cert_path
        try:
            endpoint = self.endpoints.get('health', '/secured/health')
            resp = session.request(
                method='GET',
                url=f"{self.base_url}{endpoint}",
                headers=self._get_headers(),
                timeout=self.http_read_timeout,
                allow_redirects=False,
            )
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.error("Renewed certificate validation failed: %s", exc)
            return False
        finally:
            session.close()

    def _attempt_certificate_renewal(self) -> bool:
        if self.cert_renew_method == 'legacy':
            return self._attempt_certificate_renewal_legacy()
        return self._attempt_certificate_renewal_csr()

    def _csr_subject_from_current_cert(self) -> x509.Name:
        with open(self.cert_path, "rb") as f:
            cert = x509.load_pem_x509_certificate(f.read(), default_backend())
        return cert.subject

    def _generate_csr_key_pair(self) -> Tuple[str, str]:
        private_key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
            backend=default_backend(),
        )
        subject = self._csr_subject_from_current_cert()
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(subject)
            .sign(private_key, hashes.SHA256(), default_backend())
        )
        csr_pem = csr.public_bytes(serialization.Encoding.PEM).decode("utf-8")
        key_pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        return csr_pem, key_pem

    def _attempt_certificate_renewal_csr(self) -> bool:
        try:
            csr_pem, private_key_pem = self._generate_csr_key_pair()
            payload = self.sign_certificate(csr_pem, validity_days=365)
        except Exception as exc:
            logger.error("CSR auto-renew request failed: %s", exc)
            return False

        certificate_pem = payload.get("certificate")
        if not certificate_pem:
            logger.error("CSR auto-renew response missing certificate")
            return False
        chain = payload.get("certificate_chain")
        if chain:
            certificate_pem = f"{str(certificate_pem).strip()}\n{str(chain).strip()}\n"
        return self._install_renewed_certificate_pair(
            str(certificate_pem).strip() + "\n",
            str(private_key_pem).strip() + "\n",
        )

    def _attempt_certificate_renewal_legacy(self) -> bool:
        endpoint = self.endpoints.get('generate_certificate', '/secured/generate_certificate')
        customer_id = self.customer_id or self._extract_customer_id_from_cert()
        if not customer_id:
            logger.warning("Auto-renew skipped: customer_id unavailable")
            return False

        try:
            response = self._session.request(
                method='POST',
                url=f"{self.base_url}{endpoint}",
                json={'certificate_data': {'customer_id': customer_id}},
                headers=self._get_headers(),
                timeout=self.http_read_timeout,
                allow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            logger.error("Auto-renew request failed: %s", exc)
            return False

        certificate_pem = payload.get('certificate_pem')
        private_key = payload.get('private_key') or payload.get('private_key_pem')
        if not certificate_pem or not private_key:
            logger.error("Auto-renew response missing certificate/key")
            return False
        if "ENCRYPTED PRIVATE KEY" in str(private_key):
            logger.error("Auto-renew returned encrypted private key; cannot install automatically")
            return False
        return self._install_renewed_certificate_pair(
            str(certificate_pem).strip() + "\n",
            str(private_key).strip() + "\n",
        )

    def _install_renewed_certificate_pair(self, certificate_pem: str, private_key_pem: str) -> bool:
        cert_tmp: Optional[str] = None
        key_tmp: Optional[str] = None
        try:
            cert_tmp = self._write_temp_pem(self.cert_path, certificate_pem)
            key_tmp = self._write_temp_pem(self.key_path, private_key_pem)

            if not self._validate_renewed_certificate(cert_tmp, key_tmp):
                logger.error(
                    "Auto-renew: candidate certificate failed validation; "
                    "keeping existing cert/key and session"
                )
                return False

            orig_cert = self._read_text_or_none(self.cert_path)
            orig_key = self._read_text_or_none(self.key_path)
            try:
                os.replace(cert_tmp, self.cert_path)
                cert_tmp = None
                os.replace(key_tmp, self.key_path)
                key_tmp = None
            except Exception as exc:
                logger.error("Auto-renew: install failed (%s); rolling back", exc)
                if orig_cert is not None:
                    self._atomic_write(self.cert_path, orig_cert)
                if orig_key is not None:
                    self._atomic_write(self.key_path, orig_key)
                return False

            self._session.close()
            self._session = self._build_session()
            logger.info("Certificate auto-renewed and rotated successfully")
            return True
        finally:
            for tmp in (cert_tmp, key_tmp):
                if tmp and os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    @staticmethod
    def _read_text_or_none(path: str) -> Optional[str]:
        try:
            if os.path.exists(path):
                return Path(path).read_text(encoding="utf-8")
        except OSError:
            return None
        return None

    def _ensure_certificate_freshness(self) -> None:
        if not self.mtls_enabled or not self.cert_auto_renew_enabled:
            return
        # Guard the check + renew + session swap so concurrent request threads
        # don't race on _last_cert_check_at / _session.
        with self._cert_lock:
            now_ts = time.time()
            if now_ts - self._last_cert_check_at < self.cert_check_interval_seconds:
                return
            self._last_cert_check_at = now_ts

            not_after = self._parse_certificate_validity()
            if not not_after:
                return
            remaining_days = (not_after - datetime.now(timezone.utc)).total_seconds() / 86400
            if remaining_days <= self.cert_renew_threshold_days:
                logger.info(
                    "Certificate expires in %.2f days (threshold=%s), attempting auto-renew",
                    remaining_days,
                    self.cert_renew_threshold_days
                )
                self._attempt_certificate_renewal()
    
    @contextlib.contextmanager
    def asserting_for(self, user):
        """Requests in this block carry ``user``'s principal assertion instead of the signed-in person's.

        For the access window's "explain access" (Brain Builder B14) only: an administrator asks the Brain
        whether *that* person may read a document, and the Brain answers with its own policy. Per thread, so a
        concurrent request of someone else keeps its own principal.
        """
        import threading

        local = getattr(self, "_principal_local", None)
        if local is None:
            local = self._principal_local = threading.local()
        previous = getattr(local, "user", None)
        local.user = user
        try:
            yield
        finally:
            local.user = previous

    def attach_principal_broker(self, broker) -> None:
        """Bind the broker that signs the current user into every outbound body.

        ``broker`` offers ``current_user()`` and ``assertion_for(user)``. It is
        attached after construction because create_app() builds the identity
        gate after the client; the client itself stays ignorant of Flask.
        """
        self._principal_broker = broker

    def _with_principal(self, data):
        """Attach the caller's assertion to an outgoing body.

        Fail closed when there is no authenticated user. An unsigned call
        resolves to asserted=False at the Secure API -- "unrestricted
        documents only" -- and returns *more* than a correctly scoped one.
        A wall that widens under failure is not a wall.
        """
        if self._principal_broker is None:
            return data
        # The access window asks "may this person read it?" as that person (asserting_for); otherwise the signed-in user.
        user = getattr(getattr(self, "_principal_local", None), "user", None) or self._principal_broker.current_user()
        if user is None:
            raise PermissionError(
                "No authenticated user for this request; refusing to call "
                "Knovas without a principal assertion."
            )
        assertion = self._principal_broker.assertion_for(user)
        if data is None:
            return {ASSERTION_FIELD: assertion}
        if not isinstance(data, dict):
            # Every secured endpoint takes a JSON object. A non-dict body is a
            # caller we have not accounted for; guessing how to attach the
            # assertion is how one route would quietly lose it.
            raise TypeError(
                f"Cannot attach a principal assertion to a {type(data).__name__} body."
            )
        return {**data, ASSERTION_FIELD: assertion}

    def _get_headers(self) -> Dict[str, str]:
        """Get HTTP headers for API requests."""
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'DocBridge-Integration/1.0'
        }
        
        if self.api_key:
            if self.auth_type == 'bearer':
                headers['Authorization'] = f'Bearer {self.api_key}'
            elif self.auth_type == 'api_key':
                headers['X-API-Key'] = self.api_key
        
        return headers
    
    def _rate_limit(self):
        """Apply rate limiting between requests."""
        if self._request_interval > 0:
            elapsed = time.time() - self._last_request_time
            if elapsed < self._request_interval:
                sleep_time = self._request_interval - elapsed
                time.sleep(sleep_time)
        
        self._last_request_time = time.time()
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=1, max=30),
        retry=retry_if_exception_type(_RETRYABLE_REQUEST_EXCEPTIONS)
    )
    def _make_request(
        self,
        method: str,
        endpoint: str,
        data: Optional[Dict] = None,
        params: Optional[Dict] = None
    ) -> requests.Response:
        """
        Make HTTP request with retry logic.
        
        Args:
            method: HTTP method (GET, POST, etc.)
            endpoint: API endpoint path
            data: Request body data
            params: Query parameters
            
        Returns:
            Response object
        """
        self._rate_limit()
        self._ensure_certificate_freshness()
        
        url = f"{self.base_url}{endpoint}"
        headers = self._get_headers()
        
        logger.debug(f"Making {method} request to {url}")
        data = self._with_principal(data)

        response = self._session.request(
            method=method,
            url=url,
            json=data,
            params=params,
            headers=headers,
            timeout=self.http_read_timeout,
            allow_redirects=False,
        )

        if response.status_code >= 400:
            # raise_for_status discards the body, and the body is where the API
            # says what went wrong. Without this an upstream 500 reaches the log
            # as "500 Server Error for url ..." and nothing else, which is
            # indistinguishable from a fault in this deployment.
            detail = ""
            try:
                detail = (response.text or "")[:600]
            except Exception:  # noqa: BLE001 - never fail while reporting a failure
                detail = "<response body unreadable>"
            logger.error(
                "Knovas API %s %s -> %s. Response body: %s",
                method, endpoint, response.status_code, detail or "<empty>",
            )
        response.raise_for_status()
        return response

    def _request_no_retry(
        self,
        method: str,
        endpoint: str,
        data: Optional[Dict] = None,
        params: Optional[Dict] = None,
        timeout: Optional[float] = None,
        as_person: bool = True,
        stream: bool = False,
    ) -> requests.Response:
        """
        Single HTTP request without tenacity retries (used for analytics feedback;
        avoids duplicate submissions on transient failures). ``timeout``
        replaces ``http_read_timeout`` for this one request. ``as_person=False``
        sends no assertion: only for a call that reads nothing a person's access
        could narrow. ``stream=True`` returns once the status line and headers
        are in, before the body is read (the caller reads and closes it).
        """
        self._rate_limit()
        self._ensure_certificate_freshness()
        url = f"{self.base_url}{endpoint}"
        if as_person:
            data = self._with_principal(data)
        response = self._session.request(
            method=method,
            url=url,
            json=data,
            params=params,
            headers=self._get_headers(),
            timeout=self.http_read_timeout if timeout is None else timeout,
            allow_redirects=False,
            stream=stream,
        )
        response.raise_for_status()
        return response

    def _request_quiet(
        self,
        method: str,
        endpoint: str,
        data: Optional[Dict] = None,
        timeout: Optional[float] = None,
    ) -> requests.Response:
        """One request, the assertion attached, and nothing else.

        No tenacity, no raise_for_status and no ERROR line with the body:
        the answer is returned whatever its status. Used by the
        document-fields probe, whose expected answers are a 404 or a 400 --
        through _make_request every worker would log an ERROR per probe on a
        server with the feature off -- and by graph_node_name, whose 404 is
        an ordinary answer too. Transport errors still raise. ``timeout``
        replaces ``http_read_timeout`` for this one request.
        """
        # The assertion first: with nobody signed in nothing is sent, and a
        # refused call should not cost a rate-limit slot either.
        data = self._with_principal(data)
        self._rate_limit()
        self._ensure_certificate_freshness()
        return self._session.request(
            method=method,
            url=f"{self.base_url}{endpoint}",
            json=data,
            headers=self._get_headers(),
            timeout=self.http_read_timeout if timeout is None else timeout,
            allow_redirects=False,
        )

    def secured_mode(self) -> bool:
        """Whether this client speaks the secured API over mTLS.

        Document fields exist only there: the legacy GET search has nowhere
        to carry ``where`` (D13).
        """
        return bool(self.use_secured_api and self.mtls_enabled)

    def delete_all_documents(self, confirm_client_id: str) -> Dict[str, Any]:
        """DELETE /secured/delete_all_documents — erase the whole corpus.

        There is no undo. Knovas cannot restore the documents afterwards and
        nobody else can without uploading them again.

        ``confirm_client_id`` must equal this tenant's own id. Per Secure_API.md
        it is a typo guard rather than a second credential — the server takes the
        tenant from the certificate either way and rejects a body naming anyone
        else, so there is no way to point this at another tenant. It is compared
        locally as well, so a mismatched confirmation never leaves the process.

        Uses ``_request_no_retry``: tenacity would repeat the call on a timeout,
        and a destructive request is the one kind that must not be replayed
        because the caller could not read the answer. It is sent exactly once
        whatever comes back; finishing an incomplete purge is a person's
        decision. The read timeout is ``purge_read_timeout``, not the ordinary
        one: Knovas may wait about 20 s for uploads in flight before it
        deletes anything. The answer is streamed, so its status is known even
        when its body cannot be read.

        Returns the summary for a 200: Knovas's verdict that every step
        succeeded. A 200 whose body is cut, stalls or is not JSON is still
        that verdict; the summary is then empty.

        Raises (every error but ValueError is a TenantPurgeError):
            ValueError: the confirmation is missing or does not match. Nothing
                was sent.
            TenantPurgeIncomplete: the documents are gone from search, but
                ``failed_steps`` still hold records; run it again. Also for a
                200 from a Knovas before SS-1099 that reports a table as -1.
            TenantPurgeBusy: this request deleted nothing; retry after
                ``retry_after`` seconds.
            TenantPurgeFailed: nothing was deleted, and that is known.
            TenantPurgeOutcomeOpen: anything else; it may have run.
        """
        confirm = str(confirm_client_id or '').strip()
        own = str(getattr(self, 'customer_id', '') or '').strip()
        if not confirm:
            raise ValueError('Ohne Bestaetigung der Mandanten-Id wird nichts geloescht.')
        if not own:
            raise ValueError(
                'Die eigene Mandanten-Id ist nicht bekannt (SEMANTIX_CUSTOMER_ID); '
                'ohne sie laesst sich die Bestaetigung nicht pruefen.'
            )
        if confirm != own:
            raise ValueError(
                'Die Bestaetigung entspricht nicht der Mandanten-Id dieses Zertifikats.'
            )
        logger.warning(
            'Loesche den gesamten Dokumentbestand des Mandanten %s. Nicht umkehrbar.',
            own,
        )
        response = None
        try:
            try:
                response = self._request_no_retry(
                    'DELETE',
                    '/secured/delete_all_documents',
                    data={'confirm_client_id': own},
                    timeout=(PURGE_CONNECT_TIMEOUT_SECONDS, self.purge_read_timeout),
                    stream=True,
                )
            except requests.exceptions.HTTPError as exc:
                response = exc.response
                raise self._purge_logged(_tenant_purge_error(response)) from exc
            except Exception as exc:  # noqa: BLE001 - every failure gets its outcome
                raise self._purge_logged(self._purge_transport_error(exc)) from exc
            if response.status_code != 200:
                raise self._purge_logged(_tenant_purge_error(response))
            summary = _purge_body(response)
            if not summary and response.status_code == 200:
                logger.warning('Loeschung des Bestands: Knovas meldet 200, die Antwort '
                               'selbst war nicht lesbar; ohne Zusammenfassung.')
            failed = _failed_tables_in_success(summary)
            if failed:
                raise self._purge_logged(TenantPurgeIncomplete(
                    'Knovas answered 200 with failed tables', failed, status=200,
                    error_code=None,
                ))
            return summary
        finally:
            if response is not None:
                with contextlib.suppress(Exception):
                    response.close()

    def _purge_transport_error(self, exc: BaseException) -> TenantPurgeError:
        """The outcome of a purge that got no HTTP answer: failed only when
        the request provably never left (``_never_sent``), else open."""
        if _never_sent(exc):
            return TenantPurgeFailed(f'Nicht gesendet: {type(exc).__name__}: {exc}'[:600])
        if isinstance(exc, requests.exceptions.ReadTimeout):
            return TenantPurgeOutcomeOpen(
                f'Keine Antwort binnen {self.purge_read_timeout} s', reason='no_answer',
                timeout_seconds=self.purge_read_timeout,
            )
        return TenantPurgeOutcomeOpen(f'{type(exc).__name__}: {exc}'[:600], reason='no_answer')

    @staticmethod
    def _purge_logged(error: TenantPurgeError) -> TenantPurgeError:
        # Status, code and steps only: step names are categories or tables,
        # never a document. Knovas's message adds nothing they do not say.
        logger.error(
            'Loeschung des Bestands: %s, HTTP %s %s, documents_removed=%s, offen: %s',
            type(error).__name__, error.status or '-', error.error_code or '-',
            error.documents_removed, ', '.join(getattr(error, 'failed_steps', [])) or '-',
        )
        return error

    def delete_information_object(self, pointer: str) -> Dict[str, Any]:
        """DELETE /secured/delete_information_object — remove document by pointer."""
        if not pointer or not str(pointer).strip():
            raise ValueError('pointer is required')
        endpoint = self.endpoints.get(
            'delete_information_object', '/secured/delete_information_object'
        )
        response = self._request_no_retry(
            'DELETE',
            endpoint,
            data={'pointer': str(pointer).strip()},
        )
        return response.json() if response.content else {}

    def upload_text_document(
        self,
        identifier: str,
        *,
        title: str,
        description: str,
        path: str,
        parts: List[Dict[str, Any]],
        access_groups: Optional[Union[List[str], Tuple[str, ...]]] = None,
    ) -> Dict[str, Any]:
        """Upload a document the Platform wrote itself (Markdown parts).

        Same wire protocol as a file sync -- init, then one transmit per part --
        but the text is already there, so no extraction runs. Used by the
        experiments indexer, whose documents must reach Knovas with their
        access groups: ``access_groups`` goes into the init body whenever it
        is non-empty (an empty list would read as "no restriction").

        Uses ``_request_no_retry`` throughout: a retried init or transmit
        after the server committed would duplicate document parts.

        Raises:
            ValueError: no identifier, or no part with text. Nothing was sent.
            requests.HTTPError / ConnectionError / Timeout: from the transport;
                the caller decides whether to try again.
            RuntimeError: the init answer carried no transmission key.
        """
        ident = str(identifier or '').strip()
        if not ident:
            raise ValueError('identifier is required')
        clean_parts: List[Dict[str, Any]] = []
        for part in parts or []:
            if not isinstance(part, dict):
                continue
            snippet = str(part.get('snippet') or '')
            if not snippet.strip():
                continue
            clean_parts.append({**part, 'snippet': snippet})
        if not clean_parts:
            raise ValueError('at least one part with text is required')

        init_body: Dict[str, Any] = {'identifier': ident, 'part_count': len(clean_parts)}
        title_text = str(title or '').strip()[:500]
        if title_text:
            init_body['title'] = title_text
        description_text = str(description or '').strip()[:2000]
        if description_text:
            init_body['description'] = description_text
        norm_path = _normalize_semantix_path_for_init(path)
        if norm_path:
            init_body['path'] = norm_path
        groups = [
            g for g in dict.fromkeys(str(x).strip() for x in (access_groups or ()))
            if g
        ]
        if groups:
            init_body['access_groups'] = groups

        init_endpoint = self.endpoints.get('init_transmission', '/secured/init_document_transmission')
        init_resp = self._request_no_retry(method='POST', endpoint=init_endpoint, data=init_body)
        init_json = init_resp.json() if init_resp.content else {}
        transmission_key_id = (init_json or {}).get('transmission_key_id')
        if not transmission_key_id:
            raise RuntimeError('init_document_transmission returned no transmission_key_id')

        part_endpoint = self.endpoints.get('transmit_part', '/secured/transmit_document_part')
        for idx, part in enumerate(clean_parts):
            payload = _secured_transmit_part_payload(transmission_key_id, idx, part)
            self._request_no_retry(method='POST', endpoint=part_endpoint, data=payload)

        logger.info("Text document uploaded: %s (%d part(s))", ident, len(clean_parts))
        return {'status': 'success', 'identifier': ident, 'part_count': len(clean_parts)}

    def sign_certificate(
        self,
        csr_pem: str,
        validity_days: Optional[int] = None,
        organisation: Optional[str] = None,
        as_person: bool = True,
    ) -> Dict[str, Any]:
        """POST /secured/sign_certificate — sign a tenant CSR (recommended renewal path).

        ``as_person=False``: a sync component enrolling has no signed-in person; its one-time token authorised this
        (builder.protocol.enrol). The route reads nothing, so the assertion's fail-closed rule has nothing to protect.
        """
        csr = str(csr_pem or '').strip()
        if not csr or 'BEGIN CERTIFICATE REQUEST' not in csr:
            raise ValueError('csr must be a PEM certificate signing request')
        body: Dict[str, Any] = {'csr': csr}
        if validity_days is not None:
            days = int(validity_days)
            if days < 1 or days > 1095:
                raise ValueError('validity_days must be 1–1095')
            body['validity_days'] = days
        if organisation is not None:
            org = str(organisation).strip()
            if org:
                body['organisation'] = org
        endpoint = self.endpoints.get('sign_certificate', '/secured/sign_certificate')
        response = self._request_no_retry('POST', endpoint, data=body, as_person=as_person)
        return response.json() if response.content else {}
    
    def sync_document_batch(
        self, 
        documents: List[Dict[str, Any]],
        endpoint_type: str = 'full_sync'
    ) -> Dict[str, Any]:
        """
        Synchronize a batch of documents to Knovas.
        
        Args:
            documents: List of document dictionaries
            endpoint_type: Type of endpoint ('full_sync' or 'new_doc')
            
        Returns:
            API response data
        """
        endpoint = self.endpoints.get(endpoint_type, self.endpoints['full_sync'])
        
        try:
            response = self._make_request(
                method='POST',
                endpoint=endpoint,
                data={'documents': documents}
            )
            
            result = response.json()
            logger.info(
                f"Batch sync successful: {len(documents)} documents to {endpoint}"
            )
            return result
            
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error during batch sync: {e}")
            if e.response is not None:
                logger.error(f"Response body: {e.response.text}")
            raise
        except Exception as e:
            logger.error(f"Error during batch sync: {e}")
            raise
    
    def sync_single_document(
        self, 
        document: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Synchronize a single document to Knovas.
        
        Args:
            document: Document dictionary
            
        Returns:
            API response data
        """
        if self.use_secured_api and self.mtls_enabled:
            return self._sync_single_document_secured(document)

        endpoint = self.endpoints['new_doc']
        
        try:
            response = self._make_request(
                method='POST',
                endpoint=endpoint,
                data=document
            )
            
            result = response.json()
            logger.info(f"Single document sync successful: {document.get('doc_id')}")
            return result
            
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error during single document sync: {e}")
            raise
        except Exception as e:
            logger.error(f"Error during single document sync: {e}")
            raise
    
    def search_documents(
        self,
        query: Union[str, List[str]],
        limit: int = 20,
        filters: Optional[Dict[str, Any]] = None,
        *,
        where: Optional[Dict[str, Any]] = None,
        return_fields: Optional[Union[bool, List[str]]] = None,
    ) -> Dict[str, Any]:
        """
        Search documents in Knovas.
        
        Args:
            query: Search query string
            limit: Maximum number of results
            filters: Query parameters of the legacy GET search. /secured/query
                reads no filters, so the secured path does not send them
                (spec F7); the Platform applies its own filters to the answer.
            where: Document-fields filter; sent only when given. Only the
                secured API carries it.
            return_fields: Document-field keys to return per hit; sent only
                when given. Only the secured API carries it.
            
        Returns:
            Search results

        Raises:
            ValueError: ``where`` or ``return_fields`` in legacy mode (D13).
            QueryRejected: Knovas refused a request that carried ``where``
                or ``return_fields`` with a document-fields error code.
        """
        if self.use_secured_api and self.mtls_enabled:
            extra: Dict[str, Any] = {}
            if where is not None:
                extra['where'] = where
            if return_fields is not None:
                extra['return_fields'] = return_fields
            return self._search_documents_secured(query=query, limit=limit, **extra)

        if where is not None or return_fields is not None:
            # The legacy GET has nowhere to carry them; dropping them would
            # turn a filtered search into an unfiltered one that looks filtered.
            raise ValueError(
                "where/return_fields need the secured API (use_secured_api with mTLS)."
            )

        if self.use_secured_api and not self.allow_legacy_api_fallback:
            raise RuntimeError(
                "Secured API mode is enabled but mTLS cert paths are not configured. "
                "Set SEMANTIX_CLIENT_CERT, SEMANTIX_CLIENT_KEY and SEMANTIX_CA_CERT, "
                "or explicitly enable legacy fallback for mock/dev."
            )

        endpoint = self.endpoints['search']
        params = {'query': query, 'limit': limit}
        if filters:
            params.update(filters)

        try:
            response = self._make_request(method='GET', endpoint=endpoint, params=params)
            result = response.json()
            logger.info(f"Legacy search successful: query='{query}', results={len(result.get('results', []))}")
            return result
        except Exception as e:
            logger.error(f"Error during search: {e}")
            raise
    
    def health_check(self) -> bool:
        """
        Check if Knovas API is healthy.
        
        Returns:
            True if API is healthy, False otherwise
        """
        try:
            endpoint = self.endpoints.get('health', '/secured/health')
            response = self._make_request(method='GET', endpoint=endpoint)
            
            is_healthy = response.status_code == 200
            logger.info(f"Health check: {'OK' if is_healthy else 'FAILED'}")
            return is_healthy
            
        except Exception as e:
            logger.warning(f"Health check failed: {e}")
            return False

    # ------------------------------------------------------------------
    # Knowledge Graph (Cortex)
    # Spezifikation: KnowledgeBase docs/Knovas_Developer_Kit/api/
    #                Knowledge_Graph_API.md
    # Alle Routen liegen unter /secured/graph und antworten in derselben
    # flachen Envelope wie der Rest der Secure-API.
    # ------------------------------------------------------------------

    def _graph_request(
        self,
        method: str,
        path: str,
        data: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Graph-Aufruf. Gibt den geparsten Body zurueck.

        404 bedeutet laut Spezifikation entweder 'Feature aus' (error_code
        knowledge_graph_disabled) oder 'Id unbekannt bzw. nicht deine' -
        letzteres ist ein normaler Zustand und liefert None, kein Fehler.
        """
        endpoint = f"/secured/graph{path}"
        try:
            response = self._make_request(method=method, endpoint=endpoint,
                                          data=data, params=params)
        except requests.exceptions.HTTPError as exc:
            response = exc.response
            if response is None:
                raise
            if response.status_code != 404:
                try:
                    failure = response.json() or {}
                except ValueError:
                    failure = {}
                if not isinstance(failure, dict):
                    failure = {}
                raise GraphError(
                    response.status_code,
                    failure.get('error_code'),
                    # Knovas puts its fixed text under "error" (the doc-fields
                    # envelope) or "message"; either is better than nothing.
                    # getattr, because a response double in the tests carries no
                    # reason and an AttributeError here would hide the real status.
                    failure.get('message') or failure.get('error')
                    or getattr(response, 'reason', '') or '',
                    details=failure,
                ) from exc
            body: Dict[str, Any] = {}
            try:
                body = response.json() or {}
            except ValueError:
                body = {}
            if body.get('error_code') == 'knowledge_graph_disabled':
                raise KnowledgeGraphDisabled(
                    'Der Wissensgraph ist fuer dieses Deployment nicht aktiviert'
                ) from exc
            if method.upper() != 'GET':
                # For a GET, "unknown or not yours" is ordinary. For a write it
                # means the write did not happen, and the caller can only see
                # None -- which is why a refused curation looked like a missing
                # name in the console.
                logger.error(
                    "Knovas API %s %s -> 404, so nothing was written. "
                    "Response body: %s",
                    method, endpoint, (response.text or "")[:600] or "<empty>",
                )
            else:
                logger.info("Graph 404 (unbekannte oder fremde Id): %s %s", method, endpoint)
            return None
        if response.status_code in (204, 205):
            # Documented "done, nothing to say". Parsing it fails, and the {}
            # that came back was read by every caller as a failed write -- a
            # successful delete reported as an error.
            return {'status': 'success'}
        try:
            payload = response.json()
        except ValueError:
            logger.warning(
                "Graph-Antwort ohne JSON-Body: %s %s -> %s. Body: %s",
                method, endpoint, response.status_code, (response.text or "")[:300] or "<empty>",
            )
            return {}
        if method.upper() != 'GET' and not payload:
            # A 2xx with an empty body. The status says the call was accepted and
            # the body says nothing was created, and the caller reads the falsy
            # payload as failure. Neither _make_request (no error status) nor the
            # branch above (valid JSON) says a word, so without this the write
            # fails in complete silence.
            logger.error(
                "Knovas API %s %s -> %s with an empty body; treating "
                "the write as failed. Body: %s",
                method, endpoint, response.status_code,
                (response.text or "")[:300] or "<empty>",
            )
        return payload or {}

    def graph_export(self) -> Dict[str, Any]:
        """GET /secured/graph - vollstaendiger Topologie-Export."""
        return self._graph_request('GET', '') or {}

    def graph_node_types(self) -> List[Dict[str, Any]]:
        """GET /secured/graph/node-types - Typ-Vokabular."""
        return _graph_payload_list(self._graph_request('GET', '/node-types'),
                                   'node_types', 'nodeTypes', 'types')

    def graph_nodes(self, node_type_id: Optional[str] = None,
                    q: Optional[str] = None) -> List[Dict[str, Any]]:
        """GET /secured/graph/nodes - serverseitig gefiltert.

        Der Endpunkt kennt node_type_id und q (ILIKE auf name). Die ganze
        Topologie zu ziehen und in Python zu filtern kostet eine Anfrage, die
        mit dem Mandanten waechst, fuer eine Antwort, die die Datenbank
        bereits hat.
        """
        params: Dict[str, Any] = {}
        if node_type_id:
            params['node_type_id'] = node_type_id
        if q:
            params['q'] = q
        return _graph_payload_list(
            self._graph_request('GET', '/nodes', params=params), 'nodes')

    def graph_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        """GET /secured/graph/nodes/<id> - Detail inkl. Zuordnungen und Fakten."""
        return self._graph_request('GET', f'/nodes/{quote(str(node_id), safe="")}')

    def graph_node_name(self, node_id: str, timeout: float) -> Optional[str]:
        """The name of one node as the signed-in person sees it: one
        ``GET /secured/graph/nodes/<id>``, for the auto-scope notice above
        search results (spec F3).

        None when Knovas answers 404 -- an unknown id, a node this person
        may not see (the graph answers 404, never 403) or the graph switched
        off -- or when the node has no name. The name is optional and a
        search must not wait for it: one request with the caller's
        ``timeout``, no retries, nothing logged (_request_quiet). Any other
        status raises GraphError (code only), a network error or timeout
        raises as requests raises it, and PermissionError when nobody is
        signed in (nothing is sent then).
        """
        response = self._request_quiet(
            'GET', f'/secured/graph/nodes/{quote(str(node_id), safe="")}', timeout=timeout)
        if response.status_code == 404:
            return None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            code = payload.get('error_code') if isinstance(payload, dict) else None
            raise GraphError(response.status_code, code if isinstance(code, str) else None, '')
        node = payload.get('node') if isinstance(payload, dict) else None
        if not isinstance(node, dict):
            node = payload if isinstance(payload, dict) else {}
        name = node.get('name')
        return name.strip() or None if isinstance(name, str) else None

    def graph_edges(self) -> List[Dict[str, Any]]:
        """GET /secured/graph/edges - typisierte Relationen."""
        return _graph_payload_list(self._graph_request('GET', '/edges'), 'edges')

    def graph_neighbors(self, node_id: str, depth: int = 1,
                        include_edges: bool = False) -> Dict[str, Any]:
        """GET /secured/graph/nodes/<id>/neighbors - Traversal, max. 3 Hops.

        Liefert {"neighbors": [...], "edges": [...]}. Der Endpunkt laesst den
        edges-Schluessel weg, wenn include_edges nicht verlangt wird; hier auf
        eine leere Liste normalisiert, damit Aufrufer nie auf einen fehlenden
        Schluessel verzweigen muessen.

        include_edges ist Backend-Task A2 und noch nicht ausgerollt. Ein Server
        ohne diesen Parameter antwortet weiterhin nur mit den Nachbarn: dann
        bleibt edges leer, statt die Knotenliste als Kanten auszugeben - erfundene
        Relationen waeren schlimmer als gar keine.
        """
        depth = max(1, min(3, int(depth)))
        params: Dict[str, Any] = {'depth': depth}
        if include_edges:
            params['include_edges'] = 'true'
        payload = self._graph_request(
            'GET', f'/nodes/{quote(str(node_id), safe="")}/neighbors',
            params=params) or {}
        edges = payload.get('edges') if isinstance(payload, dict) else None
        return {
            'neighbors': _graph_payload_list(payload, 'neighbors', 'nodes',
                                             strict=True),
            'edges': ([item for item in edges if isinstance(item, dict)]
                      if isinstance(edges, list) else []),
        }

    def graph_get_many(
        self,
        calls: List[Tuple[str, Optional[Dict[str, Any]]]],
        *,
        workers: int = 4,
        acquire: Optional[Any] = None,
        max_retries: int = 3,
    ) -> List[Tuple[int, Any]]:
        """Several read-only ``GET /secured/graph<path>`` calls, in parallel.

        For the views (docs/superpowers/plans/2026-10-27-process-and-spine-views.md,
        D3): a board needs the facts of a few dozen nodes, and the 200 ms
        spacing of ``_rate_limit`` alone would put that over its budget. Pacing
        here is the caller's ``acquire()``, a token bucket kept under the
        tenant's limit; a 429 waits for its ``Retry-After`` and is tried again.

        Every call gets its own principal assertion, minted here on the
        request thread: an assertion is single-use (``jti``), and the worker
        threads have no request context to mint one from.

        Returns ``(status, payload)`` per call, in order; status 599 when no
        response came back. Nothing is raised for a single failed call, so one
        unreadable node does not blank a whole view.
        """
        from concurrent.futures import ThreadPoolExecutor

        if not calls:
            return []
        self._ensure_certificate_freshness()
        bodies = [self._with_principal(None) for _ in calls]
        headers = self._get_headers()

        def one(index: int) -> Tuple[int, Any]:
            path, params = calls[index]
            url = f"{self.base_url}/secured/graph{path}"
            status, payload = 599, None
            for attempt in range(max_retries + 1):
                if acquire is not None:
                    acquire()
                try:
                    response = self._session.request(
                        method='GET', url=url, json=bodies[index], params=params,
                        headers=headers, timeout=self.http_read_timeout,
                        allow_redirects=False,
                    )
                except _RETRYABLE_REQUEST_EXCEPTIONS as exc:
                    logger.warning("Graph read %s failed: %s", path, type(exc).__name__)
                    continue
                status = response.status_code
                if status in (429, 503) and attempt < max_retries:
                    try:
                        wait = float(response.headers.get('Retry-After') or 1)
                    except ValueError:
                        wait = 1.0
                    time.sleep(min(max(wait, 0.1), 10.0))
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                break
            return status, payload

        with ThreadPoolExecutor(max_workers=max(1, min(int(workers), len(calls)))) as pool:
            return list(pool.map(one, range(len(calls))))

    def graph_facts_batch(self, node_ids: List[str]) -> Tuple[int, Any]:
        """``POST /secured/graph/facts/batch``: the facts of up to 500 nodes in one read.

        Read-only despite the verb (the ids travel in a body). Nodes the caller
        may not see are left out of the answer. No retries: the caller reads
        the status. Returns ``(status, payload)``; 599 when no response came back.
        """
        ids = [str(n) for n in node_ids]
        if len(ids) > 500:
            raise ValueError("graph_facts_batch takes at most 500 node ids")
        self._ensure_certificate_freshness()
        body = self._with_principal({"node_ids": ids})
        try:
            response = self._session.request(
                method='POST', url=f"{self.base_url}/secured/graph/facts/batch",
                json=body, headers=self._get_headers(),
                timeout=self.http_read_timeout, allow_redirects=False,
            )
        except _RETRYABLE_REQUEST_EXCEPTIONS as exc:
            logger.warning("Graph facts batch failed: %s", type(exc).__name__)
            return 599, None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return response.status_code, payload

    # -- Kuratieren (der Graph wird vom Client gepflegt, nicht abgeleitet) --

    def graph_create_node_type(self, name: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/node-types - Typ-Vokabular erweitern."""
        return self._graph_request('POST', '/node-types', data={'name': name})

    def graph_create_node(self, name: str,
                          node_type_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/nodes - Entitaet anlegen."""
        payload: Dict[str, Any] = {'name': name}
        if node_type_id:
            payload['node_type_id'] = node_type_id
        return self._graph_request('POST', '/nodes', data=payload)

    def graph_create_edge(self, node_lo: str, node_hi: str,
                          relation: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/edges - typisierte Relation zwischen Knoten."""
        return self._graph_request('POST', '/edges', data={
            'node_lo': node_lo, 'node_hi': node_hi, 'relation': relation})

    def graph_schema(self, type_id: str,
                     include_deprecated: bool = False
                     ) -> Optional[List[Dict[str, Any]]]:
        """GET /secured/graph/node-types/<id>/schema - die Felddefinitionen.

        None bei 404, [] nur fuer einen bekannten Typ ohne Felder. Die ganze
        Oberflaeche wird zur Laufzeit aus dieser Antwort erzeugt; kollabierte
        man beides auf [], zeigte ein veralteter, geloeschter oder fremder
        type_id ein leeres Formular und behauptete damit, der Typ habe keine
        Felder. Genau dieses 404-als-leer hat schon dreimal in diesem Repo
        einen fehlgeschlagenen Aufruf als Erfolg gemeldet.
        """
        params = {'include_deprecated': 'true'} if include_deprecated else {}
        payload = self._graph_request(
            'GET', f'/node-types/{quote(str(type_id), safe="")}/schema',
            params=params)
        if payload is None:
            return None
        return _graph_payload_list(payload, 'attributes')

    def graph_create_schema_attribute(
            self, type_id: str, name: str, datatype: str = 'entity_ref',
            required: bool = False, description: Optional[str] = None,
            sort_order: int = 0, enum_values: Optional[List[str]] = None,
            target_node_type_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/node-types/<id>/schema - eine Felddefinition.

        target_node_type_id gehoert zu entity_ref und wird nur mitgeschickt,
        wenn ein Zieltyp gesetzt ist: die Serverseite dafuer ist noch nicht
        ausgerollt, und ein leeres Feld waere fuer eine aeltere API ein
        unbekannter Schluessel.
        """
        data: Dict[str, Any] = {
            'name': name, 'datatype': datatype,
            'required': bool(required), 'sort_order': int(sort_order),
        }
        if description:
            data['description'] = description
        if enum_values is not None:
            data['enum_values'] = list(enum_values)
        if target_node_type_id:
            data['target_node_type_id'] = target_node_type_id
        return self._graph_request(
            'POST', f'/node-types/{quote(str(type_id), safe="")}/schema', data=data)

    def graph_update_schema_attribute(self, type_id: str, attribute_id: str,
                                      **fields: Any) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/node-types/<id>/schema/<aid>."""
        return self._graph_request(
            'PATCH',
            f'/node-types/{quote(str(type_id), safe="")}'
            f'/schema/{quote(str(attribute_id), safe="")}',
            data=dict(fields))

    def graph_deprecate_schema_attribute(self, type_id: str,
                                         attribute_id: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/node-types/<id>/schema/<aid>.

        Benannt nach dem, was der Server tut: er setzt das Attribut nur auf
        deprecated, vorhandene Fakten behalten ihre attribute_id. Eine Methode
        namens "delete" beschriebe eine Operation, die die API nicht ausfuehrt,
        und eine darauf gebaute Oberflaeche verspraeche dem Nutzer Unwahres.
        """
        return self._graph_request(
            'DELETE',
            f'/node-types/{quote(str(type_id), safe="")}'
            f'/schema/{quote(str(attribute_id), safe="")}')

    def graph_update_node_type(self, type_id: str,
                               **fields: Any) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/node-types/<id>."""
        return self._graph_request(
            'PATCH', f'/node-types/{quote(str(type_id), safe="")}', data=dict(fields))

    def graph_update_node(self, node_id: str,
                          **fields: Any) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/nodes/<id> - name, description, node_type_id
        und required_groups (die ACL des Backends).

        Ohne Felder wird nichts geschickt. Ein GET an dieser Stelle laege den
        Knoten-Envelope zurueck, und der Aufrufer liest den wahrheitswidrig als
        "gespeichert" - derselbe Fehler, den dieses Repo schon zweimal
        behoben hat. Was ein unveraendert abgeschicktes Formular bedeutet,
        entscheidet der Aufrufer, nicht der Client.
        """
        if not fields:
            raise ValueError(
                "graph_update_node braucht mindestens ein Feld: ein leerer "
                "PATCH waere ein Schreibvorgang, der nicht stattfindet.")
        return self._graph_request(
            'PATCH', f'/nodes/{quote(str(node_id), safe="")}', data=dict(fields))

    # -- Fakten (typisierte Werte an einem Knoten) -------------------------

    def graph_facts(self, node_id: str) -> Optional[List[Dict[str, Any]]]:
        """GET /secured/graph/nodes/<id>/facts - typisierte Werte am Knoten.

        None bei 404 (Knoten unbekannt oder fremd), [] fuer einen Knoten ohne
        Fakten. Wie bei graph_schema: ein Feldleser, der beides gleich
        behandelt, zeigt fuer einen geloeschten Knoten eine leere Akte statt zu
        sagen, dass es sie nicht gibt.
        """
        payload = self._graph_request(
            'GET', f'/nodes/{quote(str(node_id), safe="")}/facts')
        if payload is None:
            return None
        return _graph_payload_list(payload, 'facts')

    def graph_create_fact(self, node_id: str, value: Any,
                          attribute_id: Optional[str] = None,
                          label: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/nodes/<id>/facts.

        Der CHECK des Servers verlangt attribute_id ODER label. Hier abzulehnen
        heisst, der Aufrufer sieht die Regel - statt eines 422 aus drei Schichten
        Entfernung.
        """
        if not attribute_id and not label:
            raise ValueError("a fact needs an attribute_id or a label")
        data: Dict[str, Any] = {'value': value}
        if attribute_id:
            data['attribute_id'] = attribute_id
        else:
            data['label'] = label
        return self._graph_request(
            'POST', f'/nodes/{quote(str(node_id), safe="")}/facts', data=data)

    def graph_update_fact(self, fact_id: str,
                          **fields: Any) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/facts/<fid>."""
        return self._graph_request(
            'PATCH', f'/facts/{quote(str(fact_id), safe="")}', data=dict(fields))

    def graph_delete_fact(self, fact_id: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/facts/<fid>."""
        return self._graph_request(
            'DELETE', f'/facts/{quote(str(fact_id), safe="")}')

    def graph_delete_edge(self, edge_id: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/edges/<id> - nur manuelle Kanten."""
        return self._graph_request(
            'DELETE', f'/edges/{quote(str(edge_id), safe="")}')

    def graph_assign_knowledge(self, node_id: str,
                               pointer: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/nodes/<id>/knowledge - Dokument zuordnen."""
        return self._graph_request(
            'POST', f'/nodes/{quote(str(node_id), safe="")}/knowledge',
            data={'pointer': pointer})

    def graph_delete_node(self, node_id: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/nodes/<id> - Kaskade laut Spezifikation."""
        return self._graph_request('DELETE', f'/nodes/{quote(str(node_id), safe="")}')

    def graph_delete_node_type(self, type_id: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/node-types/<id>."""
        return self._graph_request('DELETE', f'/node-types/{quote(str(type_id), safe="")}')

    def graph_filters(self, node_id: str) -> List[Dict[str, Any]]:
        """GET /secured/graph/nodes/<id>/filters - Filter eines Knotens."""
        payload = self._graph_request(
            'GET', f'/nodes/{quote(str(node_id), safe="")}/filters')
        return _graph_payload_list(payload, 'filters')

    def graph_create_filter(self, node_id: str, query_text: str,
                            child_node_name: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/nodes/<id>/filters - Filter anlegen.

        Erzeugt bzw. bindet einen Kind-Knoten; passende Chunks der Dokumente
        des Eltern-Knotens erscheinen danach als Placements. Max. 16 pro
        Knoten, keine Filter auf filter-erzeugten Kindern (Tiefe 1).
        """
        return self._graph_request(
            'POST', f'/nodes/{quote(str(node_id), safe="")}/filters',
            data={'query_text': query_text, 'child_node_name': child_node_name})

    def graph_delete_filter(self, node_id: str, filter_id: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/nodes/<id>/filters/<fid>."""
        return self._graph_request(
            'DELETE',
            f'/nodes/{quote(str(node_id), safe="")}/filters/{quote(str(filter_id), safe="")}')

    def graph_placements(self, node_id: str,
                         status: str = 'active') -> List[Dict[str, Any]]:
        """GET /secured/graph/nodes/<id>/placements?status=active|rejected."""
        status = status if status in ('active', 'rejected') else 'active'
        payload = self._graph_request(
            'GET', f'/nodes/{quote(str(node_id), safe="")}/placements',
            params={'status': status})
        return _graph_payload_list(payload, 'placements')

    def graph_reject_placement(self, placement_id: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/placements/<pid>/reject - dauerhaft."""
        return self._graph_request(
            'POST', f'/placements/{quote(str(placement_id), safe="")}/reject')

    def graph_restore_placement(self, placement_id: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/placements/<pid>/restore - expliziter Override."""
        return self._graph_request(
            'POST', f'/placements/{quote(str(placement_id), safe="")}/restore')

    # -- Document fields (typed values per document) -------------------------
    # Contract: KnowledgeBase docs/Knovas_Developer_Kit/api/Knowledge_Graph_API.md
    # and the integration spec (4.1). Three rules hold for every method here:
    # the assertion rides in every body, GETs included (_with_principal);
    # pointers and names travel in the JSON body, never in the URL, because
    # the gateway logs request lines; and writes are sent exactly once
    # (_request_no_retry) -- a replayed PATCH that already committed would
    # come back 409 and read as a conflict the person never caused.

    def _doc_fields_call(
        self,
        method: str,
        path: str,
        *,
        data: Optional[Dict[str, Any]] = None,
        write: bool = False,
        timeout: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """One /secured/graph doc-fields call; the body without its envelope.

        404 ``NOT_FOUND`` (an unknown or invisible pointer, field or rule) is
        None, the documented "not yours". 404 ``pack_not_found`` is a
        DocFieldsError. Any other 404 -- ``HTTP_404`` for a tenant with the
        feature off -- is DocFieldsUnavailable. Every other status of 400 or
        more is a DocFieldsError carrying the code and the whitelisted
        details; no answer at all is DocFieldsError ``transport_error``.
        With ``timeout`` a read is one attempt within that many seconds, as
        a write always is: no tenacity retries.
        """
        endpoint = f"/secured/graph{path}"
        try:
            if write or timeout is not None:
                response = self._request_no_retry(
                    method=method, endpoint=endpoint, data=data, timeout=timeout)
            else:
                response = self._make_request(method=method, endpoint=endpoint, data=data)
        except requests.exceptions.HTTPError as exc:
            response = exc.response
            if response is None:
                raise DocFieldsError(503, 'transport_error', 'no response') from exc
            try:
                body = response.json()
            except ValueError:
                body = None
            body = body if isinstance(body, dict) else {}
            code = body.get('error_code')
            status = response.status_code
            if status == 404:
                if code == 'NOT_FOUND':
                    return None
                if code != 'pack_not_found':
                    logger.info("Document fields off at Knovas: %s %s -> 404 %s",
                                method, endpoint, code or '<no code>')
                    raise DocFieldsUnavailable(status=404, error_code=code) from exc
            if code is None and status == 429:
                code = 'too_many_requests'  # the rate-limit body has no error_code
            raise DocFieldsError(
                status, code,
                body.get('message') or body.get('error')
                or getattr(response, 'reason', '') or '',
                details=body,
            ) from exc
        except (requests.exceptions.RequestException, RetryError) as exc:
            raise DocFieldsError(
                503, 'transport_error', type(exc).__name__) from exc
        if response.status_code in (204, 205):
            return {}
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise DocFieldsError(502, 'invalid_response',
                                 'Knovas answered without a JSON object')
        return _doc_fields_body(payload)

    def _doc_fields_listing(self, method: str, path: str, *,
                            data: Optional[Dict[str, Any]] = None,
                            timeout: Optional[float] = None) -> Dict[str, Any]:
        """A read whose route always exists while the feature is on. A
        NOT_FOUND there is not "not yours", so it is not folded into an
        empty answer -- the same 404-as-empty that has reported failure as
        success in this client before."""
        payload = self._doc_fields_call(method, path, data=data, timeout=timeout)
        if payload is None:
            raise DocFieldsUnavailable(status=404, error_code='NOT_FOUND')
        return payload

    def doc_fields_probe(self) -> str:
        """Which document-fields capability Knovas offers this tenant.

        ``POST /secured/graph/doc-values/find`` with ``{}`` (plus the
        assertion): never billed (only success is), no side effects, one
        METADATA admission. Answers ``off``, ``values``, ``filters`` or
        ``unknown`` (spec 2.2). Sent through _request_quiet, so a feature-off
        answer leaves no ERROR line. Raises PermissionError when a broker is
        attached and nobody is signed in -- nothing was sent then.
        """
        try:
            response = self._request_quiet('POST', '/secured/graph/doc-values/find', {})
        except PermissionError:
            raise
        except requests.exceptions.RequestException as exc:
            logger.info("Document fields probe: no answer (%s)", type(exc).__name__)
            return 'unknown'
        answer = _classify_doc_fields_probe(response)
        logger.info("Document fields probe: HTTP %s -> %s",
                    getattr(response, 'status_code', '?'), answer)
        return answer

    def doc_fields(self) -> List[Dict[str, Any]]:
        """GET /secured/graph/doc-fields - the field registry, sorted by key.

        Deprecated fields are included. The first read of an empty registry
        installs ``core`` at Knovas, which is why the probe never uses this.
        """
        return _graph_payload_list(
            self._doc_fields_listing('GET', '/doc-fields'), 'fields', strict=True)

    def doc_fields_quick(self, timeout: float) -> List[Dict[str, Any]]:
        """``doc_fields()`` in one attempt within ``timeout`` seconds, for
        request threads: doc_fields_capability serves the last registry when
        Knovas does not answer, so a hung route must not hold a search for
        the client's whole retry cycle (three reads of http_read_timeout)."""
        return _graph_payload_list(
            self._doc_fields_listing('GET', '/doc-fields', timeout=timeout),
            'fields', strict=True)

    def create_doc_field(self, defn: Dict[str, Any]) -> Dict[str, Any]:
        """POST /secured/graph/doc-fields - a new field; returns the field."""
        if not isinstance(defn, dict) or not defn.get('key'):
            raise ValueError('a field definition needs at least a key')
        payload = self._doc_fields_call('POST', '/doc-fields', data=dict(defn), write=True)
        return dict((payload or {}).get('field') or {})

    def update_doc_field(self, field_id: str,
                         changes: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/doc-fields/<id>; the field, None if unknown."""
        if not isinstance(changes, dict) or not changes:
            raise ValueError(
                'update_doc_field needs at least one change: an empty PATCH '
                'would be a write that does not happen.')
        payload = self._doc_fields_call(
            'PATCH', f'/doc-fields/{quote(str(field_id), safe="")}',
            data=dict(changes), write=True)
        return None if payload is None else dict(payload.get('field') or {})

    def deprecate_doc_field(self, field_id: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/doc-fields/<id>/deprecate; None if unknown.

        The field keeps its values and still matches ``where`` by its exact
        key; uploads naming it are no longer taken.
        """
        payload = self._doc_fields_call(
            'POST', f'/doc-fields/{quote(str(field_id), safe="")}/deprecate', write=True)
        return None if payload is None else dict(payload.get('field') or {})

    def doc_field_packs(self) -> List[Dict[str, Any]]:
        """GET /secured/graph/doc-fields/packs -
        ``[{key, version, installed, installed_version}]`` (no labels)."""
        return _graph_payload_list(
            self._doc_fields_listing('GET', '/doc-fields/packs'), 'packs', strict=True)

    def install_doc_field_pack(self, pack: str) -> Dict[str, Any]:
        """POST /secured/graph/doc-fields/packs/<pack>/install -
        ``{installed, skipped, warnings}``. An unknown pack is DocFieldsError
        ``pack_not_found``."""
        payload = self._doc_fields_call(
            'POST', f'/doc-fields/packs/{quote(str(pack), safe="")}/install', write=True)
        if payload is None:
            raise DocFieldsError(404, 'pack_not_found', 'Field pack not found')
        return payload

    def doc_field_settings(self) -> Dict[str, Any]:
        """GET /secured/graph/doc-fields/settings - ``{unknown_keys, date_order}``."""
        return self._doc_fields_listing('GET', '/doc-fields/settings')

    def set_doc_field_settings(self, unknown_keys: Optional[str] = None,
                               date_order: Optional[str] = None) -> Dict[str, Any]:
        """PUT /secured/graph/doc-fields/settings with the keys given."""
        body: Dict[str, Any] = {}
        if unknown_keys is not None:
            body['unknown_keys'] = unknown_keys
        if date_order is not None:
            body['date_order'] = date_order
        if not body:
            raise ValueError('set_doc_field_settings needs unknown_keys or date_order')
        payload = self._doc_fields_call('PUT', '/doc-fields/settings', data=body, write=True)
        if payload is None:
            raise DocFieldsUnavailable(status=404, error_code='NOT_FOUND')
        return payload

    def doc_field_rules(self) -> List[Dict[str, Any]]:
        """GET /secured/graph/doc-field-rules - the live folder rules.

        Needs the tenant-admin group or full clearance at Knovas, the GET
        included (doc_fields_api.py:802-814): a 403 is a DocFieldsError
        ``registry_write_requires_full_clearance`` the caller explains.
        """
        return _graph_payload_list(
            self._doc_fields_listing('GET', '/doc-field-rules'), 'rules', strict=True)

    def put_doc_field_rule(self, prefix: str, values: Dict[str, Any]) -> Dict[str, Any]:
        """PUT /secured/graph/doc-field-rules - set a folder default.

        ``prefix`` must end in ``/``: the server matches with a raw
        ``startswith`` (rules.py:93). Returns ``{rule, reapply_job_id,
        warnings?}``; existing documents are updated by a background job.
        """
        prefix = str(prefix or '')
        if not prefix.strip() or not prefix.endswith('/'):
            raise ValueError("a rule prefix must be non-empty and end with '/'")
        if not isinstance(values, dict) or not values:
            raise ValueError('a rule needs at least one field value')
        payload = self._doc_fields_call(
            'PUT', '/doc-field-rules',
            data={'pointer_prefix': prefix, 'set': dict(values)}, write=True)
        if payload is None:
            raise DocFieldsUnavailable(status=404, error_code='NOT_FOUND')
        return payload

    def retire_doc_field_rule(self, prefix: str) -> Optional[Dict[str, Any]]:
        """DELETE /secured/graph/doc-field-rules with the prefix in the body.

        ``{retired, reapply_job_id}``; None when no live rule has the prefix.
        """
        if not str(prefix or '').strip():
            raise ValueError('a rule prefix is required')
        return self._doc_fields_call(
            'DELETE', '/doc-field-rules', data={'pointer_prefix': str(prefix)}, write=True)

    def doc_values(self, pointer: str) -> Optional[Dict[str, Any]]:
        """GET /secured/graph/doc-values with ``{"pointer"}`` in the body.

        The values view (version, title, fields, layers); None when the
        document is unknown or not visible to the person. A server that
        reads the pointer only from the query string answers 400
        ``invalid_value`` with path ``pointer``: there is deliberately no
        fallback to the query string (spec 5, S2).
        """
        pointer = str(pointer or '').strip()
        if not pointer:
            raise ValueError('pointer is required')
        return self._doc_fields_call('GET', '/doc-values', data={'pointer': pointer})

    def patch_doc_values(
        self,
        pointer: str,
        if_version: int,
        *,
        set: Optional[Dict[str, Any]] = None,  # noqa: A002 - the wire name
        unset: Optional[List[str]] = None,
        add: Optional[Dict[str, Any]] = None,
        remove: Optional[Dict[str, Any]] = None,
        fields_strict: bool = False,
        actor_ref: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/doc-values - manual values, sent once.

        ``fields_strict`` defaults to False: Knovas keeps every value it can
        normalise and returns ``warnings`` per key (``unresolved_entity``,
        ``ambiguous_date``) instead of refusing a name typed into a field
        without a target type (D12). The answer's ``fields`` is ``{}`` when
        no typed key was named; read again for the effective values.
        None when the document is unknown or not visible.
        """
        pointer = str(pointer or '').strip()
        if not pointer:
            raise ValueError('pointer is required')
        if isinstance(if_version, bool) or not isinstance(if_version, int) or if_version < 0:
            raise ValueError('if_version must be the non-negative version that was read')
        if actor_ref is not None and (not str(actor_ref).strip() or '@' in str(actor_ref)):
            # Knovas stores it on every value event; it is a pseudonymous id,
            # never an address.
            raise ValueError('actor_ref must be an opaque id, not an e-mail address')
        body: Dict[str, Any] = {'pointer': pointer, 'if_version': if_version}
        for name, value in (('set', set), ('unset', unset), ('add', add), ('remove', remove)):
            if value:
                body[name] = value
        if len(body) == 2:
            raise ValueError(
                'patch_doc_values needs set, unset, add or remove: an empty '
                'PATCH would be a write that does not happen.')
        body['fields_strict'] = bool(fields_strict)
        if actor_ref is not None:
            body['actor_ref'] = str(actor_ref)
        return self._doc_fields_call('PATCH', '/doc-values', data=body, write=True)

    def find_doc_values(
        self,
        where: Dict[str, Any],
        *,
        sort: Optional[Dict[str, Any]] = None,
        limit: int = 50,
        after: Optional[str] = None,
        return_fields: Optional[Union[bool, List[str]]] = None,
    ) -> Dict[str, Any]:
        """POST /secured/graph/doc-values/find - one page of the listing.

        ``{documents, next_after, complete, total_count?, where,
        return_fields?}``. Pages may be short or empty while ``next_after``
        is set; the walk is over when it is null. The cursor does not bind
        ``where``: send the same ``where`` for every page.
        """
        if not isinstance(where, dict) or not where:
            raise ValueError('find_doc_values needs a non-empty where')
        body: Dict[str, Any] = {
            'where': where,
            'limit': max(1, min(_DOC_FIELDS_FIND_MAX_LIMIT, int(limit))),
        }
        if sort is not None:
            body['sort'] = sort
        if after:
            body['after'] = str(after)
        if return_fields is not None:
            body['return_fields'] = return_fields
        return self._doc_fields_listing('POST', '/doc-values/find', data=body)

    # -- RBAC: Zugriffsgruppen, Dokument-ACL, Ordnerregeln ------------------

    def _rbac_request(
        self,
        method: str,
        path: str,
        data: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """RBAC-Aufruf. Gibt den geparsten Body zurueck.

        404 heisst 'unbekannt oder nicht deins' und liefert None - ein
        normaler Zustand, kein Fehler. Das entspricht der 404-statt-403-Regel
        der Secure API: keine Route verraet, dass eine Id existiert.
        """
        try:
            response = self._make_request(method=method, endpoint=path,
                                          data=data, params=params)
        except requests.exceptions.HTTPError as exc:
            response = exc.response
            if response is None or response.status_code != 404:
                raise
            if method.upper() != 'GET':
                # Fuer ein GET ist "unbekannt oder nicht deins" eine normale
                # Antwort. Fuer einen Schreibzugriff heisst dasselbe 404, dass
                # nichts geschrieben wurde -- und der Aufrufer sieht nur None.
                # Genau so meldete die Konsole 'Gruppe wurde angelegt' fuer eine
                # Gruppe, die es nie gab.
                logger.error(
                    "Knovas API %s %s -> 404, es wurde nichts geschrieben. "
                    "Antwort: %s",
                    method, path, (response.text or "")[:600] or "<leer>",
                )
            else:
                logger.info("RBAC 404 (unbekannt oder fremd): %s %s", method, path)
            return None
        if response.status_code == 204:
            return {}
        try:
            return response.json() or {}
        except ValueError:
            logger.warning(
                "RBAC-Antwort ohne JSON-Body: %s %s -> %s. Body: %s",
                method, path, response.status_code,
                (response.text or "")[:300] or "<leer>",
            )
            return {}

    def access_groups(self) -> List[Dict[str, Any]]:
        """GET /secured/access_groups - der Gruppenbaum des Mandanten, flach."""
        payload = self._rbac_request('GET', '/secured/access_groups') or {}
        return flatten_access_groups(list(payload.get('groups') or []))

    def create_access_group(
        self, name: str, parent: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """POST /secured/access_groups - neue Gruppe, optional unter parent."""
        return self._rbac_request(
            'POST', '/secured/access_groups', data={'name': name, 'parent': parent}
        )

    def rename_access_group(
        self, identifier: str, name: str
    ) -> Optional[Dict[str, Any]]:
        """PATCH /secured/access_groups/<id> - Anzeigename aendern.

        Die group_id bleibt stabil, deshalb kostet ein Rename nichts: in
        acl_reader_ids stehen Ids, keine Namen.
        """
        return self._rbac_request(
            'PATCH', f'/secured/access_groups/{quote(str(identifier), safe="")}',
            data={'name': name})

    def move_access_group(self, identifier: str, parent: str) -> Optional[Dict[str, Any]]:
        """PATCH /secured/access_groups/<id> with ``parent`` - hang the group under another (Brain Builder B14).

        A Brain that does not move groups yet ignores the field; the caller reads the tree back to know.
        """
        return self._rbac_request(
            'PATCH', f'/secured/access_groups/{quote(str(identifier), safe="")}',
            data={'parent': str(parent)})

    def delete_access_group(self, identifier: str) -> bool:
        """DELETE /secured/access_groups/<id>. True, wenn geloescht."""
        result = self._rbac_request(
            'DELETE', f'/secured/access_groups/{quote(str(identifier), safe="")}')
        return result is not None

    def document_access(self, pointer: str) -> Optional[Dict[str, Any]]:
        """GET /secured/document_access - die ACL genau eines Dokuments."""
        return self._rbac_request(
            'GET', '/secured/document_access', params={'pointer': str(pointer)})

    def document_readable(self, pointer: str) -> bool:
        """Whether the signed-in person may read this document. Never raises.

        Knovas decides, not the Platform. The alternative -- fetching the ACL
        and evaluating it here -- would be a second copy of a policy whose own
        reference implementation warns that walking the tree on both sides
        inverts the model, and a wall that disagrees with the backend about
        who may read what is worse than no wall.

        Any failure answers False. This gates files the Platform serves off its
        own disk, so an unreachable backend must close the door, not open it.
        """
        try:
            payload = self._rbac_request(
                'GET', '/secured/document_readable',
                params={'pointer': str(pointer)},
            )
        except Exception as exc:  # noqa: BLE001 - transport, TLS, HTTP, JSON
            logger.warning(
                "document_readable failed for %r; refusing the document: %s",
                pointer, exc,
            )
            return False
        if not isinstance(payload, dict):
            # A 404 from _rbac_request lands here as None. Unknown is refused.
            return False
        return payload.get('readable') is True

    def set_document_access(
        self,
        pointer: str,
        access_groups: List[str],
        acting_as: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """PUT /secured/document_access - ersetzt die ACL vollstaendig.

        Ersetzen, nicht ergaenzen: der Client schickt die vollstaendige
        Zielmenge, damit 'eine Gruppe entfernen' kein zweites Verb braucht.

        `access_groups` ist die Zuweisung, `acting_as` die eigene Freigabe
        des Aufrufers - zwei verschiedene Dinge. Der Server prueft damit,
        dass niemand in eine Gruppe einordnet, die er nicht dominiert.

        Ein Dokument, das so gesetzt wird, verlaesst seine Ordnerregel: ab
        dann entscheidet nur noch die eigene Zuweisung (genau ein Governor).
        """
        body: Dict[str, Any] = {
            'pointer': str(pointer),
            'access_groups': list(access_groups),
        }
        if acting_as is not None:
            body['acting_as'] = list(acting_as)
        return self._rbac_request('PUT', '/secured/document_access', data=body)

    def documents(
        self,
        after: Optional[str] = None,
        limit: int = 100,
        prefix: Optional[str] = None,
        group: Optional[str] = None,
        unrestricted: bool = False,
        conflicts: bool = False,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        """GET /secured/documents - eine Keyset-Seite des Dokumentbestands.

        `after` ist der `next_after` der vorigen Antwort. Die Seite wird
        NICHT ueber einen Offset geblaettert: bei grossen Mandanten waere das
        oberhalb von QUERY_MAXIMUM_RESULTS schlicht ein Fehler.

        Gefiltert wird mit der eigenen Freigabe des Aufrufers. Wer aus einem
        Mandat ausgeschlossen ist, sieht es auch hier nicht.
        """
        params: Dict[str, Any] = {'limit': int(limit)}
        if after:
            params['after'] = str(after)
        if prefix:
            params['prefix'] = str(prefix)
        if group:
            params['group'] = str(group)
        if status:
            params['status'] = str(status)
        if unrestricted:
            params['unrestricted'] = 'true'
        if conflicts:
            # Wire-Vertrag aus der Design-Spec (5.4). Das Backend wertet den
            # Parameter noch nicht aus - er wird durchgereicht, nicht erfunden.
            params['conflicts'] = 'true'
        payload = self._rbac_request('GET', '/secured/documents', params=params)
        if payload is None:
            # 404 on a *collection* is not "no documents" — it is the endpoint
            # not being there. Flattening it to {} produced an inventory page
            # reading "0 Dokument(e)", which is what a correctly empty tenant
            # looks like, with the difference recorded only at INFO.
            logger.error(
                "Knovas API GET /secured/documents -> 404. The document inventory "
                "endpoint is not available for this tenant; the console cannot "
                "distinguish that from an empty result without this."
            )
            return {'documents': [], 'total_count': 0, 'unavailable': True}
        return payload

    def iter_documents(
        self, max_pages: int = 10_000, **kwargs: Any
    ) -> Iterator[Dict[str, Any]]:
        """Laeuft den Cursor bis zum Ende ab und liefert einzelne Dokumente.

        `max_pages` ist eine Schleifenbremse, keine Fachgrenze: ein Server,
        der denselben Cursor wiederholt, darf uns nicht endlos drehen.
        """
        after = kwargs.pop('after', None)
        seen: set = set()
        for _ in range(max(1, int(max_pages))):
            page = self.documents(after=after, **kwargs)
            for row in page.get('documents') or []:
                yield row
            after = page.get('next_after')
            if not after or after in seen:
                return
            seen.add(after)

    def folder_rules(self) -> List[Dict[str, Any]]:
        """GET /secured/folder_rules - alle Ordnerregeln des Mandanten."""
        payload = self._rbac_request('GET', '/secured/folder_rules') or {}
        return list(payload.get('rules') or [])

    def create_folder_rule(
        self,
        pointer_prefix: str,
        access_groups: List[str],
        acting_as: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """POST /secured/folder_rules - Ordner einer Gruppe zuordnen.

        Dokumente, die spaeter unter diesen Pfad eingelesen werden, erben die
        Regel beim Ingest. Genau das verhindert, dass ein erneuter Abgleich
        eine geschlossene Wand wieder oeffnet.
        """
        body: Dict[str, Any] = {
            'pointer_prefix': str(pointer_prefix),
            'access_groups': list(access_groups),
        }
        if acting_as is not None:
            body['acting_as'] = list(acting_as)
        return self._rbac_request('POST', '/secured/folder_rules', data=body)

    def update_folder_rule(
        self,
        rule_id: str,
        access_groups: List[str],
        acting_as: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """PATCH /secured/folder_rules/<id> - Gruppen einer Ordnerregel aendern.

        Das ist ein einziger Datenbankschreibvorgang, egal wie viele
        Dokumente unter dem Ordner liegen: auf den Chunks steht die Regel-Id,
        nicht die aufgeloeste Gruppenmenge.
        """
        body: Dict[str, Any] = {'access_groups': list(access_groups)}
        if acting_as is not None:
            body['acting_as'] = list(acting_as)
        return self._rbac_request(
            'PATCH', f'/secured/folder_rules/{quote(str(rule_id), safe="")}',
            data=body)

    def delete_folder_rule(self, rule_id: str) -> bool:
        """DELETE /secured/folder_rules/<id>. True, wenn geloescht."""
        result = self._rbac_request(
            'DELETE', f'/secured/folder_rules/{quote(str(rule_id), safe="")}')
        return result is not None

    def format_document_payload(
        self,
        doc_id: str,
        akten_id: Optional[str],
        doc_type: Optional[str],
        file_path: str,
        timestamp: datetime,
        file_size: int,
        file_hash: str,
        additional_metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Format document data for API submission.
        
        Args:
            doc_id: Document ID
            akten_id: Akten ID
            doc_type: Document type
            file_path: Relative file path
            timestamp: Document timestamp
            file_size: File size in bytes
            file_hash: File hash (SHA256)
            additional_metadata: Additional metadata fields
            
        Returns:
            Formatted document payload
        """
        payload = {
            'doc_id': str(doc_id),
            'akten_id': str(akten_id) if akten_id else None,
            'type': doc_type,
            'path': file_path,
            'timestamp': timestamp.isoformat() if isinstance(timestamp, datetime) else timestamp,
            'size': file_size,
            'hash': file_hash
        }
        
        if additional_metadata:
            payload.update(additional_metadata)
        
        return payload

    def _search_documents_secured(
        self,
        query: Union[str, List[str]],
        limit: int,
        where: Optional[Dict[str, Any]] = None,
        return_fields: Optional[Union[bool, List[str]]] = None,
    ) -> Dict[str, Any]:
        endpoint = self.endpoints.get('query', '/secured/query')
        # The new keys reach the body builder only when given, so a query
        # without them takes exactly the path it always took.
        extra: Dict[str, Any] = {}
        if where is not None:
            extra['where'] = where
        if return_fields is not None:
            extra['return_fields'] = return_fields
        try:
            response = self._make_request(
                method='POST',
                endpoint=endpoint,
                data=self._secured_query_request_body(query, limit=limit, **extra),
            )
        except requests.exceptions.HTTPError as exc:
            rejected = _query_rejection(exc, where_sent=where is not None) if extra else None
            if rejected is not None:
                raise rejected from exc
            raise
        result = _unwrap_secured_query_response(response.json())
        # Coerce to [] so a null/absent "results" never crashes None[:limit].
        raw_hits = (result.get("results") or [])[:limit]

        normalized_results = []
        for raw in raw_hits:
            if not isinstance(raw, dict):
                continue
            row = _secured_query_hit_to_row(raw)
            # The server's own ranking (ColBERT rerank, name-prefilter boost).
            # `score` is the stage-1 cosine of the best chunk and sorts
            # differently; the UI keeps this order (PLATFORM_KEEP_SERVER_ORDER).
            row["server_rank"] = len(normalized_results) + 1
            normalized_results.append(row)

        if normalized_results and all(
            r.get("page_number") is None
            and r.get("sentence_number") is None
            and not (r.get("top_chunks") or [])
            for r in normalized_results[:3]
        ):
            raw0 = raw_hits[0] if raw_hits and isinstance(raw_hits[0], dict) else {}
            logger.info(
                "Secured query: no page/sentence in first hits; raw[0] keys=%s "
                "page_number=%r sentence_number=%r top_chunks=%r",
                sorted(raw0.keys()) if raw0 else [],
                raw0.get("page_number"),
                raw0.get("sentence_number"),
                raw0.get("top_chunks") if isinstance(raw0.get("top_chunks"), list) else raw0.get("top_chunks"),
            )

        semantix_meta = {
            'status': result.get('status'),
            'message': result.get('message'),
            'result_count': result.get('result_count'),
            'pointers': result.get('pointers'),
            'query_session_id': result.get('query_session_id'),
        }
        semantix_meta.update(_secured_query_honesty(result))

        return {
            'results': normalized_results,
            'total': len(normalized_results),
            'semantix': semantix_meta,
        }

    def _sync_single_document_secured(self, document: Dict[str, Any]) -> Dict[str, Any]:
        identifier = str(document.get('doc_id') or document.get('path') or 'unknown')
        parts, init_fields, partial = _secured_transmit_parts_from_document(document)
        if partial:
            logger.warning(
                "Secured single document %s is partial: %s",
                identifier,
                " ".join(f"{k}={v}" for k, v in sorted(partial.items())),
            )

        init_endpoint = self.endpoints.get('init_transmission', '/secured/init_document_transmission')
        init_body: Dict[str, Any] = {
            'identifier': identifier,
            'part_count': len(parts),
        }
        init_body.update(init_fields)

        # Non-idempotent: never retry init/transmit — a retried 4xx/5xx (or a
        # retried connection error after the server already committed) would
        # create duplicate document parts. Use the no-retry request path.
        init_resp = self._request_no_retry(
            method='POST',
            endpoint=init_endpoint,
            data=init_body,
        ).json()

        transmission_key_id = init_resp.get('transmission_key_id')
        if not transmission_key_id:
            raise RuntimeError('init_document_transmission returned no transmission_key_id')

        part_endpoint = self.endpoints.get('transmit_part', '/secured/transmit_document_part')
        for idx, part in enumerate(parts):
            payload = _secured_transmit_part_payload(transmission_key_id, idx, part)
            if idx == 0 and ('page_number' in payload or 'sentence_number' in payload):
                logger.info(
                    "Secured transmit part 0 location page=%s sentence=%s doc=%s",
                    payload.get('page_number'),
                    payload.get('sentence_number'),
                    identifier,
                )
            self._request_no_retry(method='POST', endpoint=part_endpoint, data=payload)

        logger.info(f"Secured single document sync successful: {identifier}")
        result: Dict[str, Any] = {'status': 'success', 'identifier': identifier, 'mode': 'secured'}
        if partial:
            # Counts only (GI-EXTRACT-04): the caller can tell the operator
            # that the scan pages did not all make it.
            result['partial'] = dict(partial)
        return result


class BatchProcessor:
    """Process documents in batches for API submission."""
    
    def __init__(
        self, 
        api_client: KnovasAPIClient,
        batch_size: Optional[int] = None
    ):
        """
        Initialize batch processor.
        
        Args:
            api_client: KnovasAPIClient instance
            batch_size: Number of documents per batch
        """
        self.api_client = api_client
        
        config = get_config()
        self.batch_size = batch_size or config.get_int('api.rate_limit.batch_size', 100)
    
    def process_documents_in_batches(
        self,
        documents: List[Dict[str, Any]],
        endpoint_type: str = 'full_sync',
        progress_callback: Optional[callable] = None
    ) -> Dict[str, Any]:
        """
        Process list of documents in batches.
        
        Args:
            documents: List of document dictionaries
            endpoint_type: API endpoint type
            progress_callback: Optional callback function(current, total, batch_result)
            
        Returns:
            Summary of processing results
        """
        total_docs = len(documents)
        processed = 0
        failed = 0
        results = []
        
        logger.info(f"Starting batch processing: {total_docs} documents, batch_size={self.batch_size}")
        
        for i in range(0, total_docs, self.batch_size):
            batch = documents[i:i + self.batch_size]
            batch_num = (i // self.batch_size) + 1
            total_batches = (total_docs + self.batch_size - 1) // self.batch_size
            
            try:
                logger.info(f"Processing batch {batch_num}/{total_batches} ({len(batch)} documents)")
                
                result = self.api_client.sync_document_batch(batch, endpoint_type)
                results.append(result)
                
                processed += len(batch)
                
                if progress_callback:
                    progress_callback(processed, total_docs, result)
                
            except Exception as e:
                logger.error(f"Batch {batch_num} failed: {e}")
                failed += len(batch)
        
        summary = {
            'total': total_docs,
            'processed': processed,
            'failed': failed,
            'success_rate': (processed / total_docs * 100) if total_docs > 0 else 0,
            'batches': len(results),
            'results': results
        }
        
        logger.info(
            f"Batch processing complete: {processed}/{total_docs} successful, "
            f"{failed} failed ({summary['success_rate']:.1f}% success rate)"
        )
        
        return summary
