"""Route local files by type and lightweight document inspection."""

import re
from zipfile import ZipFile

TEXT_EXTENSIONS = set("""
.txt .md .markdown .rst .adoc .log .csv .tsv .json .jsonl .ndjson .yaml .yml
.toml .ini .cfg .conf .xml .tex .bib .sql .graphql .ipynb .svg
.py .pyi .js .mjs .cjs .ts .jsx .tsx .css .scss .sh .bash .zsh .fish .ps1
.bat .cmd .c .h .cc .cpp .hpp .cs .java .kt .kts .swift .rs .go .rb .php
.pl .lua .r .jl .m .scala .dart .vue .svelte .proto .ex .exs .zig
""".split())
TEXT_NAMES = {"dockerfile", "makefile", "gemfile", "rakefile", "license", "readme", "authors", "cmakelists.txt"}
WORKBOOKS = {".xlsx", ".xlsm", ".xls"}
OFFICE = {".docx", ".pptx"}
WEB = {".html", ".htm"}
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}
ZIP_INPUTS = OFFICE | {".xlsx", ".xlsm", ".epub"}
DOCUMENTS = WORKBOOKS | OFFICE | WEB | IMAGES | {".pdf", ".epub"}


def is_direct(source):
    return source.suffix.lower() in TEXT_EXTENSIONS or source.name.lower() in TEXT_NAMES


def guard_zip(path, expanded_limit):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 50_000 or sum(item.file_size for item in entries) > expanded_limit:
            raise ValueError("ZIP file exceeds the allowed expanded size or member count")
        if any(item.flag_bits & 1 for item in entries):
            raise ValueError("Encrypted ZIP members are unsupported")


def office_layout(source):
    """Only inspect small XML parts. An uncertain result keeps the ordinary route."""
    with ZipFile(source) as archive:
        members = archive.namelist()
        parts = ["word/document.xml"] if source.suffix.lower() == ".docx" else [
            name for name in members if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
        ]
        tables = columns = 0
        for part in parts[:24]:
            if part not in members:
                continue
            with archive.open(part) as handle:
                xml = handle.read(512 * 1024)
            tables += len(re.findall(rb"<(?:w:tbl|a:tbl)[\s>]", xml))
            columns += len(re.findall(rb"<w:cols\b[^>]*w:num=\"(?:[2-9]|[1-9]\d+)\"", xml))
        return tables >= 3 or columns > 0 or len(parts) >= 30


def pdf_signals(source):
    """Sample PDF text layers. Return a route and a human-readable reason."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return "layout", "PDF text-layer probe unavailable (pypdf missing)"
    try:
        reader = PdfReader(source)
        count = len(reader.pages)
        if not count:
            return "layout", "PDF has no readable pages in the probe"
        pages = [
            reader.pages[index].extract_text() or ""
            for index in sorted({0, min(1, count - 1), count // 2, count - 1})
        ]
    except Exception:
        return "layout", "PDF text-layer probe could not read the document"
    text = "\n".join(pages)
    lengths = [len(re.sub(r"\s", "", page)) for page in pages]
    if max(lengths) < 80 or sum(length < 40 for length in lengths) * 2 >= len(pages):
        return "research", "sampled PDF pages have sparse text (possible scan)"
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    math = len(re.findall(r"[∑∫√∞∂≤≥≠αβγλ∇]|\\(?:frac|begin)\b", text))
    academic = re.search(r"\b(?:abstract|arxiv)\b|\bdoi\s*:|摘要|参考文献", text, re.I)
    if cjk >= 30 or math >= 4 or academic:
        return "research", "sampled PDF text suggests Chinese, mathematics, or academic structure"
    return "layout", "text-bearing PDF with layout to preserve"


def route(source, profile):
    suffix = source.suffix.lower()
    if suffix in WORKBOOKS:
        return ["workbook"], "one CSV per worksheet"
    if suffix in IMAGES:
        return ["mineru", "docling"], "image input requires OCR"
    if suffix == ".pdf":
        if profile == "auto":
            profile, reason = pdf_signals(source)
        else:
            reason = f"explicit PDF profile: {profile}"
        candidates = {
            "research": ["mineru", "docling", "markitdown", "pypdf"],
            "layout": ["docling", "mineru", "markitdown", "pypdf"],
            "simple": ["markitdown", "pypdf", "docling", "mineru"],
        }
        return candidates[profile], reason
    if suffix in OFFICE:
        complex_layout = profile in {"layout", "research"} or (profile == "auto" and office_layout(source))
        if complex_layout:
            return ["docling", "markitdown"], "Office structure may need layout extraction"
        return ["markitdown", "docling"], "ordinary Office document"
    if suffix in WEB:
        return ["markitdown", "html-text"], "local web snapshot"
    return ["markitdown"], "EPUB document"
