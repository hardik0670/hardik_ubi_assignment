from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from app.services.extractor import ExtractionResult, _find_anchor_bbox

# Detect legal/agreement headings & numbered clauses generalized across documents
SECTION_HEADING_RE = re.compile(
    r"^(?:section\s+\d+(?:\.\d+)*|article\s+[ivxlcdm\d]+|schedule\s+[a-z0-9]+|annex(?:ure)?\s+[a-z0-9]+|\d+\.\s+[A-Z][^\n]{2,90})\b[:\.\-]?\s*(.*)$",
    re.IGNORECASE,
)
CLAUSE_START_RE = re.compile(
    r"^(?:\d+\.\d+(?:\.\d+)*|[a-z]\)|\(\w+\)|clause\s+\d+(?:\.\d+)*)\s+",
    re.IGNORECASE,
)


@dataclass
class ChunkData:
    page_number: int
    page_end: int
    chunk_index: int
    chunk_type: str  # clause | table_row | header_metadata | handwritten_note | page_text
    parent_section: Optional[str]
    section_path: Optional[str]
    text: str
    surrounding_context: Optional[str]
    bbox: Optional[List[float]]
    text_anchor: Optional[str]


def _merge_bboxes(bboxes: List[Optional[List[float]]]) -> Optional[List[float]]:
    valid = [b for b in bboxes if b and len(b) == 4]
    if not valid:
        return None
    return [
        round(min(b[0] for b in valid), 4),
        round(min(b[1] for b in valid), 4),
        round(max(b[2] for b in valid), 4),
        round(max(b[3] for b in valid), 4),
    ]


def build_chunks(result: ExtractionResult, filename: str) -> List[ChunkData]:
    """Structure-aware clause & row-level chunker.
    - Tracks parent section headings across pages (crucial for 24-page agreements!)
    - Emits fine-grained clause chunks with surrounding neighbor context
    - Emits grouped or single structured table rows preserving headers (great for 173-row GST register!)
    - Emits a compact metadata/parties summary chunk for fast bill-to vs seller vs manufacturer retrieval
    """
    chunks: List[ChunkData] = []
    idx = 0

    # 1. Compact metadata / parties header chunk if fields were extracted
    if result.fields:
        meta_lines = [f"Document: {filename} (type: {result.doc_type})"]
        first_bbox = None
        first_page = 1
        for f in result.fields[:40]:
            if f.field_value is not None:
                meta_lines.append(f"{f.field_group}.{f.field_name}: {f.field_value} (page {f.page_number})")
                if first_bbox is None and f.bbox:
                    first_bbox = f.bbox
                    first_page = f.page_number
        if len(meta_lines) > 1:
            chunks.append(
                ChunkData(
                    page_number=first_page,
                    page_end=first_page,
                    chunk_index=idx,
                    chunk_type="header_metadata",
                    parent_section="Document Header & Parties",
                    section_path=f"{filename} > Header & Parties",
                    text="\n".join(meta_lines),
                    surrounding_context=f"Structured fields extracted from {filename}.",
                    bbox=first_bbox,
                    text_anchor=meta_lines[1][:180] if len(meta_lines) > 1 else filename,
                )
            )
            idx += 1

    # 2. Clause / paragraph chunks with persistent cross-page parent_section
    current_section: Optional[str] = None
    clause_records: List[dict] = []  # collect first so we can attach prev/next surrounding_context!

    for pg in result.pages:
        lines = pg.lines or [{"text": ln, "bbox": None} for ln in pg.transcription_text.splitlines() if ln.strip()]
        if not lines:
            continue

        cur_buf: List[str] = []
        cur_bboxes: List[Optional[List[float]]] = []
        cur_len = 0

        def _flush_clause(chunk_type: str = "clause"):
            if not cur_buf:
                return
            txt = "\n".join(cur_buf).strip()
            # Collapse single PDF line-wrap breaks inside flowing prose while preserving header line breaks
            if len(cur_buf) > 1 and not any(ln.startswith("[") for ln in cur_buf):
                txt = re.sub(r"(?<!\n)\n(?!\n)", " ", txt)
                txt = re.sub(r"\s{2,}", " ", txt).strip()
            if len(txt) < 12:
                cur_buf.clear()
                cur_bboxes.clear()
                return
            clause_records.append(
                {
                    "page_number": pg.page_number,
                    "chunk_type": "handwritten_note" if pg.has_handwriting and "[handwritten" in txt.lower() else chunk_type,
                    "parent_section": current_section or f"Page {pg.page_number}",
                    "text": txt,
                    "bbox": _merge_bboxes(cur_bboxes),
                    "text_anchor": cur_buf[0][:180],
                }
            )
            cur_buf.clear()
            cur_bboxes.clear()

        for ln_obj in lines:
            line = (ln_obj.get("text") or "").strip()
            if not line:
                continue
            bbox = ln_obj.get("bbox")

            # Detect new major section heading (keep headings concise < 120 chars)
            if len(line) <= 120 and SECTION_HEADING_RE.match(line):
                _flush_clause("clause")
                current_section = line[:200]
                cur_buf.append(line)
                cur_bboxes.append(bbox)
                cur_len = len(line)
                continue

            # Detect numbered sub-clause (e.g., 14.3, 12.2.1, b)) — flush previous clause for pinpoint retrieval!
            if CLAUSE_START_RE.match(line) and cur_len > 80:
                _flush_clause("clause")
                cur_len = 0

            cur_buf.append(line)
            cur_bboxes.append(bbox)
            cur_len += len(line) + 1

            # Soft split around ~550 chars to keep clause-level retrieval razor sharp
            if cur_len >= 550 and (line.endswith(".") or line.endswith(";") or line.endswith(":")):
                _flush_clause("clause")
                cur_len = 0
            elif cur_len >= 950:
                _flush_clause("clause")
                cur_len = 0

        _flush_clause("clause")

    # Populate surrounding_context from adjacent clauses in the same or neighboring page
    for i, rec in enumerate(clause_records):
        prev_txt = clause_records[i - 1]["text"][-220:] if i > 0 else ""
        next_txt = clause_records[i + 1]["text"][:220] if i + 1 < len(clause_records) else ""
        parts = []
        if prev_txt:
            parts.append(f"[Prev] ...{prev_txt}")
        if next_txt:
            parts.append(f"[Next] {next_txt}...")
        chunks.append(
            ChunkData(
                page_number=rec["page_number"],
                page_end=rec["page_number"],
                chunk_index=idx,
                chunk_type=rec["chunk_type"],
                parent_section=rec["parent_section"],
                section_path=f"{filename} > {rec['parent_section']}",
                text=rec["text"],
                surrounding_context=" | ".join(parts) if parts else None,
                bbox=rec["bbox"],
                text_anchor=rec["text_anchor"],
            )
        )
        idx += 1

    # 3. Structured table rows (individual rows for invoices/small tables; compact batches of 5 for dense 173-row registers!)
    row_groups: dict[tuple[int, str], list] = {}
    for r in result.rows:
        key = (r.page_number, r.section_name or "Table")
        row_groups.setdefault(key, []).append(r)

    dense_mode = len(result.rows) > 40
    for (p_num, sec_name), r_list in row_groups.items():
        if not dense_mode or len(r_list) <= 5:
            for r in r_list:
                if r.raw_cells:
                    row_txt = " | ".join(f"{k}: {v}" for k, v in r.raw_cells.items() if v is not None and str(v).strip() != "")
                else:
                    parts = []
                    if r.description:
                        parts.append(r.description)
                    if r.quantity is not None:
                        parts.append(f"qty={r.quantity}")
                    if r.unit_price is not None:
                        parts.append(f"unit_price={r.unit_price}")
                    if r.amount is not None:
                        parts.append(f"amount={r.amount}")
                    row_txt = " | ".join(parts)
                if not row_txt.strip():
                    continue
                bbox = r.bbox
                if bbox is None and r.text_anchor:
                    _, bbox = _find_anchor_bbox(result.pages, r.text_anchor, p_num)
                chunks.append(
                    ChunkData(
                        page_number=p_num,
                        page_end=p_num,
                        chunk_index=idx,
                        chunk_type="table_row",
                        parent_section=sec_name,
                        section_path=f"{filename} > {sec_name}",
                        text=f"[{r.row_kind}] {row_txt}",
                        surrounding_context=f"Section: {sec_name} (page {p_num})",
                        bbox=bbox,
                        text_anchor=(r.text_anchor or row_txt)[:180],
                    )
                )
                idx += 1
        else:
            # Batch dense register rows in groups of 5 preserving header keys on every row
            step = 5
            for start in range(0, len(r_list), step):
                batch = r_list[start : start + step]
                lines_txt = []
                for r in batch:
                    if r.raw_cells:
                        lines_txt.append(
                            f"Row {r.row_index + 1} [{r.row_kind}]: "
                            + " | ".join(f"{k}={v}" for k, v in r.raw_cells.items() if v is not None and str(v).strip() != "")
                        )
                    elif r.description:
                        lines_txt.append(f"Row {r.row_index + 1}: {r.description}")
                if not lines_txt:
                    continue
                chunks.append(
                    ChunkData(
                        page_number=p_num,
                        page_end=p_num,
                        chunk_index=idx,
                        chunk_type="table_row",
                        parent_section=sec_name,
                        section_path=f"{filename} > {sec_name}",
                        text="\n".join(lines_txt),
                        surrounding_context=f"Dense table section '{sec_name}', page {p_num} (rows {batch[0].row_index + 1}–{batch[-1].row_index + 1})",
                        bbox=_merge_bboxes([r.bbox for r in batch]),
                        text_anchor=(batch[0].text_anchor or lines_txt[0])[:180],
                    )
                )
                idx += 1

    # 4. Flags / discrepancies / handwritten notes indexed too so Q&A can surface mismatches!
    for fl in result.flags:
        if fl.flag_type in ("reconciliation_mismatch", "ambiguous_handwriting", "handwritten_note", "illegible_region"):
            chunks.append(
                ChunkData(
                    page_number=fl.page_number,
                    page_end=fl.page_number,
                    chunk_index=idx,
                    chunk_type="handwritten_note" if "handwrit" in fl.flag_type else "header_metadata",
                    parent_section="Extraction Warnings & Notes",
                    section_path=f"{filename} > Warnings & Notes",
                    text=f"[{fl.flag_type}] {fl.message}",
                    surrounding_context=f"Automated extraction warning on page {fl.page_number}",
                    bbox=fl.bbox,
                    text_anchor=(fl.text_anchor or fl.message)[:180],
                )
            )
            idx += 1

    return chunks
