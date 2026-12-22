from pathlib import Path
from io import BytesIO
import re
from uuid import uuid4
from .formatter import parse_question

QUESTION_START = re.compile(r"(?im)^[ \t]*(?:question[ \t]+|q[ \t]*)?(\d{1,3})[ \t]*[\).:-][ \t]+")
SOURCE_MARKER = re.compile(r"\[(PAGE|SLIDE)\s+(\d+)\]", re.I)
TOPIC_MARKER = re.compile(r"(?i)^\s*(?:unit|module|topic|chapter)\s*(?:[-:#\dIVX]+)?\s*[:.)–—-]\s*(.{2,120})\s*$")


def _page_text_in_reading_order(page):
    """Return page text and a conservative signal for multi-column layouts."""
    words = page.get_text("words")
    lines = {}
    for word in words:
        lines.setdefault(round(float(word[1]) / 4), []).append(word)
    split_gaps = []
    for line in lines.values():
        line = sorted(line, key=lambda word: word[0])
        for index, (left, right) in enumerate(zip(line, line[1:])):
            gap = right[0] - left[2]
            if (gap >= max(50, page.rect.width * 0.10)
                    and index + 1 >= 2 and len(line) - index - 1 >= 2):
                split_gaps.append((gap, (left[2] + right[0]) / 2))
    cut = None
    for _, candidate in sorted(split_gaps, reverse=True):
        supporting = sum(1 for _, other in split_gaps if abs(other - candidate) < 35)
        if supporting >= 2:
            cut = candidate
            break
    if cut is not None:
        def words_for_column(column):
            selected = [word for word in words
                        if (word[0] < cut) == (column == "left")]
            line_map = {}
            for word in selected:
                line_map.setdefault(round(float(word[1]) / 4), []).append(word)
            ordered_lines = sorted(line_map.values(), key=lambda items: min(word[1] for word in items))
            return "\n".join(" ".join(word[4] for word in sorted(items, key=lambda word: word[0]))
                             for items in ordered_lines)
        text = "\n".join(part for part in (words_for_column("left"), words_for_column("right")) if part)
        return text, True
    return page.get_text("text", sort=True).strip(), False

def extract_pptx(path: str) -> str:
    from pptx import Presentation

    prs = Presentation(path)
    pages = []
    for slide_no, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                texts.append(shape.text.strip())
        if texts:
            pages.append(f"[SLIDE {slide_no}]\n" + "\n".join(texts))
    return "\n\n".join(pages)

def extract_pdf(path: str) -> str:
    import pymupdf as fitz

    doc = fitz.open(path)
    pages = []
    for page_no, page in enumerate(doc, 1):
        # Asking PyMuPDF to sort blocks by position gives more stable reading
        # order for ordinary columns while preserving the source text itself.
        text, _ = _page_text_in_reading_order(page)
        if text:
            pages.append(f"[PAGE {page_no}]\n{text}")
    return "\n\n".join(pages)

def extract_document(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext == ".pptx":
        return extract_pptx(path)
    if ext == ".pdf":
        return extract_pdf(path)
    raise ValueError("Only PPTX and PDF files are supported.")

def extract_document_bytes(data: bytes, filename: str) -> str:
    """Extract text from upload bytes without creating a plaintext disk copy."""
    ext = Path(filename).suffix.lower()
    if ext == ".pptx":
        from pptx import Presentation
        prs = Presentation(BytesIO(data))
        pages = []
        for slide_no, slide in enumerate(prs.slides, 1):
            texts = [shape.text.strip() for shape in slide.shapes
                     if hasattr(shape, "text") and shape.text.strip()]
            if texts:
                pages.append(f"[SLIDE {slide_no}]\n" + "\n".join(texts))
        return "\n\n".join(pages)
    if ext == ".pdf":
        import pymupdf as fitz
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            pages = []
            for page_no, page in enumerate(doc, 1):
                text, _ = _page_text_in_reading_order(page)
                if text:
                    pages.append(f"[PAGE {page_no}]\n{text}")
            return "\n\n".join(pages)
        finally:
            doc.close()
    raise ValueError("Only PPTX and PDF files are supported.")

def extract_questions(path: str):
    raw = extract_document(path)
    return extract_questions_from_text(raw)

def extract_questions_from_bytes(data: bytes, filename: str):
    return extract_questions_from_text(extract_document_bytes(data, filename))


def extract_questions_with_diagnostics_from_bytes(data: bytes, filename: str):
    """Extract questions and return a page-level report suitable for review.

    The report deliberately describes extraction quality without claiming that
    every visual question was captured. Scanned pages are flagged for OCR and
    are never silently treated as empty/complete.
    """
    ext = Path(filename).suffix.lower()
    raw = extract_document_bytes(data, filename)
    _, questions = extract_questions_from_text(raw)
    pages = []
    if ext == ".pdf":
        import pymupdf as fitz
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            for page_no, page in enumerate(doc, 1):
                page_text, multi_column = _page_text_in_reading_order(page)
                page_questions = [q for q in questions
                                  if q.get("source_reference", {}).get("kind") == "page"
                                  and q.get("source_reference", {}).get("location") == page_no]
                has_images = bool(page.get_images(full=True))
                ocr_required = len(page_text) < 40 and has_images
                equation_like = bool(re.search(r"(?:[=∑∫√≤≥±×÷]|\b[A-Za-z]\s*=\s*\d)", page_text))
                table_like = "\t" in page_text or bool(re.search(r"\S {4,}\S", page_text))
                pages.append({
                    "page": page_no,
                    "text_extracted": bool(page_text),
                    "text_characters": len(page_text),
                    "image_count": len(page.get_images(full=True)),
                    "multi_column_suspected": multi_column,
                    "diagram_or_vector_art_present": bool(page.get_drawings()) or has_images,
                    "equation_like_content": equation_like,
                    "table_like_layout_suspected": table_like,
                    "ocr_required": ocr_required,
                    "candidate_questions": len(page_questions),
                    "accepted_questions": len(page_questions),
                    "rejected_candidates": 0,
                    "duplicates": 0,
                    "failure_reasons": (["Scanned/image-only content requires OCR before question extraction."]
                                        if ocr_required else []),
                })
                if multi_column:
                    pages[-1]["failure_reasons"].append(
                        "Multi-column reading order was reconstructed by column; review the preview."
                    )
                if equation_like or table_like or pages[-1]["diagram_or_vector_art_present"]:
                    pages[-1]["failure_reasons"].append(
                        "Structured visual or mathematical content was detected; verify it against the source page."
                    )
        finally:
            doc.close()
    else:
        slide_count = len(re.findall(r"\[SLIDE\s+\d+\]", raw, re.I))
        for slide_no in range(1, slide_count + 1):
            slide_questions = [q for q in questions
                               if q.get("source_reference", {}).get("kind") == "slide"
                               and q.get("source_reference", {}).get("location") == slide_no]
            pages.append({"page": slide_no, "text_extracted": True,
                          "text_characters": 0, "image_count": 0,
                          "multi_column_suspected": False,
                          "diagram_or_vector_art_present": False,
                          "equation_like_content": False,
                          "table_like_layout_suspected": False,
                          "ocr_required": False, "candidate_questions": len(slide_questions),
                          "accepted_questions": len(slide_questions),
                          "rejected_candidates": 0, "duplicates": 0,
                          "failure_reasons": []})
    # Count short numbered blocks that the parser rejected. Exact duplicate
    # question bodies are reported, not silently removed.
    starts = list(QUESTION_START.finditer(raw))
    candidate_pages = {}
    page_marker = re.compile(r"\[(?:PAGE|SLIDE)\s+(\d+)\]", re.I)
    markers = list(page_marker.finditer(raw))
    for index, match in enumerate(starts):
        marker = next((item for item in reversed(markers) if item.start() < match.start()), None)
        page_no = int(marker.group(1)) if marker else 1
        end = starts[index + 1].start() if index + 1 < len(starts) else len(raw)
        block = re.sub(r"\[(?:PAGE|SLIDE)\s+\d+\]\s*", "", raw[match.start():end], flags=re.I).strip()
        candidate_pages.setdefault(page_no, []).append(len(block) >= 8)
    rejected = sum(1 for values in candidate_pages.values() for accepted in values if not accepted)
    for page in pages:
        page["pages_processed"] = 1
        candidates = candidate_pages.get(page["page"], [])
        page["candidate_questions"] = len(candidates)
        page["accepted_questions"] = sum(1 for accepted in candidates if accepted)
        page["rejected_candidates"] = sum(1 for accepted in candidates if not accepted)
        if page["rejected_candidates"]:
            page["failure_reasons"].append("One or more numbered candidates were too short to accept.")
    seen = set()
    duplicates = 0
    for question in questions:
        body = QUESTION_START.sub("", question["text"], count=1)
        normalized = " ".join(body.casefold().split())
        if normalized in seen:
            duplicates += 1
            page_no = question.get("source_reference", {}).get("location")
            page = next((item for item in pages if item["page"] == page_no), None)
            if page:
                page["duplicates"] += 1
        seen.add(normalized)
    report = {
        "pages_processed": len(pages),
        "text_extracted": sum(page["text_characters"] for page in pages),
        "candidate_questions": len(starts),
        "accepted_questions": len(questions),
        "rejected_candidates": rejected,
        "duplicates": duplicates,
        "ocr_required_pages": [page["page"] for page in pages if page["ocr_required"]],
        "pages": pages,
        "limitations": ["Visual content, equations, tables, and column reading order may not be represented in extracted text."],
    }
    return raw, questions, report

def extract_questions_from_text(raw: str):
    matches = list(QUESTION_START.finditer(raw))
    source_markers = list(SOURCE_MARKER.finditer(raw))
    questions = []
    source_marker_index = 0
    current_source_marker = None
    current_topic = None
    topic_cursor = 0
    for i, match in enumerate(matches):
        start = match.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        topic_context = raw[topic_cursor:start]
        heading_candidates = re.findall(r"(?m)^([^\n\[]+)$", topic_context)
        for heading in heading_candidates:
            topic_match = TOPIC_MARKER.match(heading)
            if topic_match:
                current_topic = topic_match.group(1).strip()
        topic_cursor = match.end()
        block = raw[start:end].strip()
        block = re.sub(r"\[(?:PAGE|SLIDE)\s+\d+\]\s*", "", block, flags=re.I).strip()
        block = "\n".join(line for line in block.splitlines()
                          if not TOPIC_MARKER.match(line.strip())).strip()
        if len(block) >= 8:
            while (
                source_marker_index < len(source_markers)
                and source_markers[source_marker_index].start() <= start
            ):
                current_source_marker = source_markers[source_marker_index]
                source_marker_index += 1
            source_reference = {
                "ordinal": len(questions) + 1,
                "source_number": int(match.group(1)),
            }
            if current_source_marker:
                source_reference["kind"] = current_source_marker.group(1).lower()
                source_reference["location"] = int(current_source_marker.group(2))
            questions.append({
                "id": f"Q{len(questions)+1:03d}",
                "question_id": uuid4().hex,
                "source_number": int(match.group(1)),
                "source_reference": source_reference,
                "text": block,
                "formatted": parse_question(block),
                "topic": current_topic,
                "topic_status": "HEADING" if current_topic else "UNKNOWN",
            })
    return raw, questions
