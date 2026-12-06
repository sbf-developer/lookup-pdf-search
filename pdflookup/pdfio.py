from __future__ import annotations

import re
from itertools import groupby
from pathlib import Path

# Qt has to load before MuPDF. On Windows the two ship overlapping DLLs,
# and importing MuPDF first crashes the process.
import PySide6  # noqa: F401
import pymupdf as fitz

from pdflookup.model import Document, Word
from pdflookup.textutil import build_sentences, make_word, split_token

_ACRONYM = r"(?:[A-Z]{2,8}|[A-Z](?: [A-Z]){1,7})"
_SLASH_ACRONYM = re.compile(rf"(?<!\w)(?P<left>{_ACRONYM}) */ *(?P<right>{_ACRONYM})(?!\w)")


def index_pdf(path: str, progress=None, should_stop=None) -> Document | None:
    file_path = Path(path)
    name = file_path.name
    try:
        source = fitz.open(path)
    except Exception as exc:
        return Document.failed(str(file_path), name, str(exc))
    try:
        if source.needs_pass:
            return Document.failed(str(file_path.resolve()), name, "This PDF is password protected.")
        page_count = source.page_count
        sizes: list[tuple[float, float]] = []
        words: list[Word] = []
        for page_index in range(page_count):
            if should_stop and should_stop():
                return None
            if progress:
                progress(name, page_index + 1, page_count)
            page = source.load_page(page_index)
            rect = page.rect
            sizes.append((float(rect.width), float(rect.height)))
            words.extend(_words_on_page(page, page_index))
        sentences = build_sentences(words)
        resolved = str(file_path.resolve())
        if words:
            return Document(
                path=resolved,
                name=name,
                page_count=page_count,
                page_sizes=sizes,
                words=words,
                sentences=sentences,
                has_text=True,
            )
        return Document(
            path=resolved,
            name=name,
            page_count=page_count,
            page_sizes=sizes,
            words=[],
            sentences=[],
            has_text=False,
            error="No text layer. Scans and photos cannot be searched.",
        )
    except Exception as exc:
        return Document.failed(str(file_path), name, str(exc))
    finally:
        source.close()


def _raw_words(page):
    flags = 0
    if hasattr(fitz, "TEXT_DEHYPHENATE"):
        flags |= fitz.TEXT_DEHYPHENATE
    try:
        return page.get_text("words", sort=True, flags=flags) or []
    except TypeError:
        return page.get_text("words") or []


def _map_rect(page, x0: float, y0: float, x1: float, y1: float):
    if not page.rotation:
        return x0, y0, x1, y1
    try:
        rect = fitz.Rect(x0, y0, x1, y1) * page.rotation_matrix
        return float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)
    except Exception:
        return x0, y0, x1, y1


def merge_line_hyphens(items: list[tuple]) -> list[tuple]:
    merged = []
    index = 0
    while index < len(items):
        text, x0, y0, x1, y1, block, line, word_no = items[index]
        if text.endswith("-") and index + 1 < len(items):
            next_text, nx0, ny0, nx1, ny1, next_block, next_line, _next_no = items[index + 1]
            left = text[:-1]
            if (
                left
                and left[-1].isalpha()
                and next_text[:1].islower()
                and next_block == block
                and next_line != line
            ):
                merged.append(
                    (
                        left + next_text,
                        min(x0, nx0),
                        min(y0, ny0),
                        max(x1, nx1),
                        max(y1, ny1),
                        block,
                        line,
                        word_no,
                    )
                )
                index += 2
                continue
        merged.append(items[index])
        index += 1
    return merged


def _words_on_page(page, page_index: int) -> list[Word]:
    items = []
    for entry in _raw_words(page):
        x0, y0, x1, y1, text, block, line, word_no = entry[:8]
        text = str(text).strip()
        if not text:
            continue
        x0, y0, x1, y1 = _map_rect(page, float(x0), float(y0), float(x1), float(y1))
        items.append((text, x0, y0, x1, y1, int(block), int(line), int(word_no)))
    items.sort(key=lambda item: (item[5], item[6], item[7]))
    items = merge_line_hyphens(items)
    words: list[Word] = []
    for _, line in groupby(items, key=lambda item: (item[5], item[6])):
        words.extend(_index_line(list(line), page_index))
    return words


def _index_line(items: list[tuple], page: int):
    # Keep display fragments tied to their source boxes. Search can normalize
    # a spaced initialism without rewriting what appears in the preview.
    text = " ".join(item[0] for item in items)
    matches = list(_SLASH_ACRONYM.finditer(text)) if '/' in text else []
    starts = []
    offset = 0
    if matches:
        for item in items:
            starts.append(offset)
            offset += len(item[0]) + 1
    aliases = {}
    for alias in matches:
        indices = [i for i, start in enumerate(starts)
                   if start < alias.end() and start + len(items[i][0]) > alias.start()]
        first, last = indices[0], indices[-1]
        start, end = starts[first], starts[last] + len(items[last][0])
        if any(c.isalnum() for c in text[start:alias.start()] + text[alias.end():end]):
            continue
        aliases[first] = (last, alias, start, end)
    index = 0
    while index < len(items):
        raw, x0, y0, x1, y1, block, line, _ = items[index]
        if index in aliases:
            last, alias, start, end = aliases[index]
            boundary = alias.start('right')
            for side, lo, hi in (('left', start, boundary), ('right', boundary, end)):
                rects = []
                for i in range(index, last + 1):
                    token, left, top, right, bottom, *_ = items[i]
                    a = max(lo - starts[i], 0)
                    b = min(hi - starts[i], len(token))
                    if a < b:
                        scale = (right - left) / len(token)
                        rects.append((left + a * scale, top, left + b * scale, bottom))
                bounds = (min(r[0] for r in rects), min(r[1] for r in rects),
                          max(r[2] for r in rects), max(r[3] for r in rects))
                yield make_word(text[lo:hi], page, *bounds, block, line,
                                joins_previous=side == 'right', norm=alias[side].replace(' ', '').lower())
            index = last + 1
            continue
        cursor = x0
        scale = (x1 - x0) / len(raw)
        for i, piece in enumerate(split_token(raw, keep_punctuation=True)):
            end = cursor + len(piece) * scale
            yield make_word(piece, page, cursor, y0, end, y1, block, line, joins_previous=i > 0)
            cursor = end
        index += 1
