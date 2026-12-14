"""Build a per-document section index and a global workspace entry point."""

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from context_text import (
    DATA_EXTENSIONS, FORMULA, IMAGE, MIB, PROSE_EXTENSIONS, TOKEN_METHOD,
    blocks, estimate, estimate_file, keywords, load_bounded, make_chunks, normal_anchor, topic_labels,
)

INDEX_REVISION = 3
READABLE = {"converted", "cached", "direct"}
DATA_REVIEW = {".csv", ".tsv", ".json", ".jsonl", ".ndjson"}


def atomic_bytes(path, content):
    if not path.is_symlink() and path.is_file() and path.read_bytes() == content:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".index-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=True, indent=2) + "\n").encode()


def safe_workspace_path(root, relative):
    path = root / relative
    if Path(relative).is_absolute() or ".." in Path(relative).parts or path.resolve() != path:
        raise ValueError("artifact path leaves the workspace or traverses a symbolic link")
    return path


def local_reference(parent, target):
    try:
        parts = urlsplit(target)
    except ValueError:
        return None
    if parts.scheme or parts.netloc or not parts.path or parts.path.startswith(("/", "\\")):
        return None
    return (parent / unquote(parts.path)).resolve()


def md_text(text):
    # Display untrusted names as text, including in headings and link labels.
    return re.sub(r"([\\<>\[\]*_#\x60])", r"\\\1", " ".join(str(text).split()))


def md_link(label, target):
    return "[" + md_text(label) + "](" + quote(str(target), safe="/:.@-") + ")"


def display_locations(entry):
    if entry.get("markdown"):
        return "artifact", entry["markdown"]
    return "source", entry.get("read_from")


def read_body_path(root, entry):
    kind, location = display_locations(entry)
    if kind == "artifact":
        return safe_workspace_path(root, location)
    path = Path(location)
    if path.resolve() != path:
        raise ValueError("source path changed; rerun Workspace")
    stat = path.stat()
    if stat.st_mtime_ns != entry["mtime_ns"] or stat.st_size != entry["bytes"]:
        raise ValueError("source changed; rerun Workspace")
    return path


def references(match):
    return next(value for value in match.groups() if value is not None)


def page_origins(root, entry):
    """Accept only uniquely matched text from documented structured page metadata."""
    backend = entry.get("backend")
    if backend not in {"docling", "mineru"} or Path(entry["source"]).suffix.lower() != ".pdf":
        return {}, None
    known = defaultdict(list)
    picked = next((name for name in entry.get("structured", [])
                   if backend == "docling" or "structured_content" in name or "content_list" in name), None)
    if not picked:
        return {}, None
    try:
        data = json.loads(load_bounded(safe_workspace_path(root, picked), 8 * MIB))
    except (OSError, ValueError):
        return {}, None

    def add(text, pages):
        if not isinstance(text, str):
            return
        normalized = normal_anchor(text)
        if len(normalized) >= 12 and pages:
            known[normalized].append(pages)

    if backend == "docling" and isinstance(data, dict):
        for text in data.get("texts", []):
            if not isinstance(text, dict):
                continue
            pages = [origin["page_no"] for origin in text.get("prov", [])
                     if isinstance(origin, dict) and type(origin.get("page_no")) is int and origin["page_no"] > 0]
            add(text.get("text"), pages)
    elif backend == "mineru":
        if isinstance(data, dict):
            groups = [(page.get("page_idx"), page.get("blocks", []))
                      for page in data.get("pages", []) if isinstance(page, dict)]
        elif isinstance(data, list):
            groups = [(block.get("page_idx"), [block]) for block in data if isinstance(block, dict)]
        else:
            groups = []
        for page, blocks in groups:
            if type(page) is int and page >= 0:
                for block in blocks:
                    if isinstance(block, dict):
                        add(block.get("text") or block.get("content"), [page + 1])
    return {key: values[0] for key, values in known.items() if len(values) == 1}, picked


def office_signals(source):
    """Report evidence from bounded OOXML parts, without interpreting active content."""
    with ZipFile(source) as archive:
        names = archive.namelist()
        parts = [name for name in names if name == "word/document.xml" or re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]
        seen = set()
        for name in parts[:24]:
            with archive.open(name) as handle:
                sample = handle.read(256 * 1024)
            if re.search(rb"<m:oMath(?:[\s>]|Para\b)", sample):
                seen.add("formula")
            if re.search(rb"<(?:w|a):tbl(?:[\s>])", sample):
                seen.add("table")
            if re.search(rb"<(?:w|a):t(?:\s[^>]*)?>[^<\s]", sample):
                seen.add("text")
        assets = [name for name in names if re.match(r"(?:word|ppt|xl)/media/[^/]+$", name)]
        return seen, len(assets)


def quality_checks(source, entry, body, text, chunks, root, model_pages, probe_pypdf):
    flags = []
    if not chunks:
        flags.append("没有章节可检索，完整文件仍可按路径读取。")
    if entry.get("backend") == "workbook" and source.suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        flags.append("工作表 CSV 保留单元格数据，复杂格式、图表结构及显示精度需核对原工作簿。")
    if source.suffix.lower() in {".docx", ".pptx", ".xlsx", ".xlsm"}:
        try:
            signals, original_images = office_signals(source)
            if "formula" in signals and not FORMULA.search(text):
                flags.append("源 Office 样本检测到数学公式，Markdown 未检测到对应公式标记。")
            if "table" in signals and not any("table" in chunk["kinds"] for chunk in chunks):
                flags.append("源 Office 样本检测到表格，Markdown 未检测到表格结构。")
            if "text" in signals and sum(char.isalnum() for char in text) < 12:
                flags.append("源 Office 样本包含文本，转换正文文本很少。")
            if original_images > len(entry.get("images", [])):
                flags.append("源 Office 媒体数量超过可用图片产物数量，可能存在未导出的媒体。")
        except (OSError, ValueError, KeyError, BadZipFile):
            flags.append("无法完成 Office 源结构抽检。")
    if probe_pypdf and source.suffix.lower() == ".pdf" and source.stat().st_size <= 64 * MIB:
        try:
            from pypdf import PdfReader
            reader = PdfReader(source)
            count = len(reader.pages)
            pages = [reader.pages[i] for i in sorted({0, count // 2, count - 1})] if count else []
            sample = [page.extract_text() or "" for page in pages]
            if any(FORMULA.search(page) for page in sample) and not FORMULA.search(text):
                flags.append("源 PDF 抽样文本包含公式信号，Markdown 未检测到公式标记。")
            if any(len(page.strip()) < 20 for page in sample):
                flags.append("部分抽样页文本层稀疏，请与原 PDF 核对扫描页、图片及文字。")
            if entry["backend"] == "pypdf" and len(model_pages) < count:
                flags.append(f"文本回退有 {count - len(model_pages)} 页未生成可定位正文。")
            if not entry.get("images") and any(page.images.keys() for page in pages):
                flags.append("PDF 抽样页包含嵌入图像，转换结果没有独立图片资源。")
        except Exception:
            flags.append("无法完成 PDF 源文本层抽检。")
    known_assets = {safe_workspace_path(root, name) for name in entry.get("images", [])}
    missing = {target for match in IMAGE.finditer(text)
               if (target := local_reference(body.parent, references(match))) and target not in known_assets
               and (entry["backend"] != "direct" or not (target.is_relative_to(body.parent) and target.is_file()))}
    if missing:
        flags.append(f"检测到 {len(missing)} 个本地图片引用未随转换解析为可用资源。")
    if source.suffix.lower() == ".pdf" and not model_pages:
        flags.append("章节未能可靠映射到 PDF 原始页，使用正文行号和结构化产物定位。")
    if any(chunk["tokens"] > 2000 for chunk in chunks):
        flags.append("含不可无损拆分的大段内容，较小的导出预算可能无法纳入。")
    return flags


def extract_summaries(raw, chunks):
    summaries = {}
    for chunk in chunks:
        begin, end = chunk["bytes"]
        text = raw[begin:end].decode("utf-8-sig" if begin == 0 else "utf-8")
        if not any(kind == "paragraph" for kind in chunk["kinds"]):
            continue
        lines = text.splitlines(keepends=True)
        for first_line, last_line, kind, _ in blocks(lines):
            if kind != "paragraph":
                continue
            excerpt = "".join(lines[first_line:last_line]).strip()
            if excerpt.startswith(("![", "<")):
                continue
            # Keep complete source sentences. Large fragments are omitted instead of paraphrased.
            first = re.match(r".+?[。！？]|.+?[.!?](?=\s|$)", excerpt, re.S)
            quotation = excerpt if len(excerpt) <= 280 else first[0] if first else ""
            if 12 <= len(quotation) <= 280:
                line = chunk["lines"][0] + first_line
                summaries[chunk["id"]] = {"quote": quotation, "lines": [line, line + quotation.count("\n")]}
                break
    return summaries


def asset_metadata(root, entry):
    if entry.get("backend") == "workbook":
        rel = next((path for path in entry.get("structured", []) if path.endswith("/sheets.json")), None)
        if rel:
            sheets = json.loads(load_bounded(safe_workspace_path(root, rel), MIB))["worksheets"]
            return [{"label": sheet["name"], "path": str(Path(rel).parent / sheet["csv"]),
                     "rows": sheet["rows"], "max_columns": sheet["max_columns"],
                     "visibility": sheet["visibility"]} for sheet in sheets]
    if entry["backend"] == "direct" and Path(entry["source"]).suffix.lower() in DATA_REVIEW:
        return [{"label": Path(entry["source"]).name, "source": True}]
    return []


def build_document(root, entry, options, probe_pypdf):
    source = Path(entry["source"])
    body = read_body_path(root, entry)
    metadata = asset_metadata(root, entry)
    data_only = entry["backend"] == "direct" and source.suffix.lower() in DATA_EXTENSIONS
    size = body.stat().st_size
    mode = "data-metadata" if data_only else ("size-limit" if size > options.index_max_mib * MIB else "text")
    if mode != "text":
        estimate_meta = estimate_file(body)
        return {
            "index_mode": mode, "chunks": [], "source_data": metadata,
            "topics": ["数据与分析"] if data_only else topic_labels(source.name),
            "overview": "原始数据按文件读取" if data_only else "正文超过自动分块上限，按需直接读取",
            "tokens": estimate_meta["tokens"], "token_sampled": estimate_meta["sampled"],
            "quality": ["只建立元数据索引，完整文件仍可按路径读取。"],
        }
    try:
        raw = load_bounded(body, options.index_max_mib * MIB)
        text = raw.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL in text input")
    except UnicodeError:
        return {"index_mode": "encoding", "chunks": [], "source_data": metadata,
                "topics": topic_labels(source.name), "overview": "直接读取或在工作区另行解码",
                "tokens": None, "token_sampled": False,
                "quality": ["正文不是受支持的 UTF-8 文本，已跳过分块。"]}
    if entry["backend"] == "direct" and sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("source changed while indexing")
    anchors, page_source = page_origins(root, entry)
    markdown = entry["backend"] != "direct" or source.suffix.lower() in PROSE_EXTENSIONS
    chunks = make_chunks(raw, entry["file_id"], options.chunk_tokens, markdown,
                         pypdf=entry["backend"] == "pypdf", anchors=anchors)
    headings = list(dict.fromkeys(" / ".join(chunk["section"]) for chunk in chunks if chunk["section"]))[:5]
    terms = keywords(text, 8)
    overview = "；".join(headings) if headings else "关键词 " + "、".join(terms) if terms else "正文"
    pages = {page for chunk in chunks for page in chunk["source_pages"]}
    report = quality_checks(source, entry, body, text, chunks, root, pages, probe_pypdf)
    return {
        "index_mode": mode, "chunks": chunks, "source_data": metadata, "keywords": terms,
        "topics": topic_labels(source.name + "\n" + text[:48_000]), "overview": overview,
        "tokens": estimate(text), "token_sampled": False, "quality": report,
        "page_source": page_source, "summaries": extract_summaries(raw, chunks) if options.summaries else {},
    }


def section_markdown(folder, root, entry, document):
    kind, location = display_locations(entry)
    path = root / location if kind == "artifact" else Path(location)
    lines = ["# " + md_text(entry["display_path"]), "", md_link("L3 完整正文或数据", os.path.relpath(path, folder)), ""]
    if document.get("summaries"):
        lines.extend(["[抽取式摘要](summaries.json)", ""])
    if document.get("page_source"):
        lines.extend([md_link("解析器页码元数据", os.path.relpath(root / document["page_source"], folder)), ""])
    for sheet in document["source_data"]:
        target = path if sheet.get("source") else root / sheet["path"]
        details = f' · {sheet["rows"]} 行 × ≤{sheet["max_columns"]} 列 · {sheet["visibility"]}' if "rows" in sheet else ""
        lines.append("- " + md_link(sheet["label"], os.path.relpath(target, folder)) + details)
    if document["source_data"]:
        lines.append("")
    for chunk in document["chunks"]:
        pages = (" · 原始页 " + ", ".join(map(str, chunk["source_pages"]))) if chunk["source_pages"] else ""
        title = " / ".join(chunk["section"]) or "正文"
        lines.extend([f'<a id="{chunk["id"]}"></a>', "## " + md_text(title), "",
                      f'- 分块 ID {chunk["id"]}',
                      f'- L3 行 {chunk["lines"][0]}–{chunk["lines"][1]}{pages} · 约 {chunk["tokens"]} tokens',
                      "- 关键词 " + md_text("、".join(chunk["keywords"])), ""])
    return ("\n".join(lines) + "\n").encode()


def load_document(root, entry):
    path = safe_workspace_path(root, entry["sections_json"])
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != entry["sections_sha256"]:
        raise ValueError("chapter index checksum does not match; rerun Workspace")
    return json.loads(raw)


def update_document(root, entry, options, probe_pypdf):
    # The identity is independent of the current batch and of manifest timestamps.
    kind, body = display_locations(entry)
    key = json_bytes([INDEX_REVISION, entry["sha256"], entry["display_path"], body,
                      entry.get("body_sha256"), options.index_max_mib, options.chunk_tokens,
                      options.summaries, probe_pypdf])
    relative = Path("context") / entry["file_id"] / sha256(key).hexdigest()[:24]
    folder = safe_workspace_path(root, str(relative))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    catalog = folder / "sections.json"
    integrity = folder / "index-integrity.json"
    sections = folder / "SECTIONS.md"
    summary_file = folder / "summaries.json"
    document = None
    if not options.refresh:
        try:
            checksums = json.loads(safe_workspace_path(root, str(integrity.relative_to(root))).read_text())
            for name, checksum in checksums.items():
                if name not in {"sections.json", "SECTIONS.md", "summaries.json"}:
                    raise ValueError("unexpected index member")
                path = safe_workspace_path(root, str(relative / name))
                if sha256(path.read_bytes()).hexdigest() != checksum:
                    raise ValueError("damaged chapter index")
            if not {"sections.json", "SECTIONS.md"} <= checksums.keys():
                raise ValueError("incomplete chapter index")
            document = json.loads(catalog.read_bytes())
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    cached = document is not None
    if not cached:
        document = build_document(root, entry, options, probe_pypdf)
        summaries = document.pop("summaries", {})
        files = {catalog: json_bytes(document), sections: section_markdown(
            folder, root, entry, {**document, "summaries": summaries},
        )}
        if summaries:
            files[summary_file] = json_bytes({"method": "extractive-source-quote", "by_chunk": summaries})
        for path, content in files.items():
            atomic_bytes(path, content)
        atomic_bytes(integrity, json_bytes({path.name: sha256(content).hexdigest() for path, content in files.items()}))
    entry.update(
        status_index="cached" if cached else "built", index_mode=document["index_mode"],
        sections=str(sections.relative_to(root)), sections_json=str(catalog.relative_to(root)),
        sections_sha256=sha256(catalog.read_bytes()).hexdigest(),
        chunks=len(document["chunks"]), topics=document["topics"], overview=document["overview"],
        keywords=document.get("keywords", []), tokens=document["tokens"],
        token_sampled=document["token_sampled"], token_method=TOKEN_METHOD,
    )
    if options.summaries and summary_file.is_file():
        entry["summaries"] = str(summary_file.relative_to(root))
    entry["warnings"].extend(document["quality"])
    return document["chunks"]


def label_path(path, anchor):
    try:
        return path.relative_to(anchor).as_posix()
    except ValueError:
        return path.name


def add_workspace_indexes(root, manifest, options, probe_pypdf):
    paths = [Path(raw).expanduser().resolve() for raw in options.inputs]
    anchor = Path(os.path.commonpath([str(path if path.is_dir() else path.parent) for path in paths]))
    files_by_hash, chunks_by_hash, units_by_hash = defaultdict(list), defaultdict(list), defaultdict(list)
    for entry in manifest["entries"]:
        path = Path(entry["source"])
        entry.setdefault("warnings", [])
        entry["display_path"] = label_path(path, anchor)
        entry["file_id"] = "f" + sha256(str(path).encode()).hexdigest()[:20]
        entry.setdefault("tokens", None)
        entry["token_method"] = TOKEN_METHOD
        if "mtime_ns" in entry:
            entry["modified_at"] = datetime.fromtimestamp(entry["mtime_ns"] // 1_000_000_000, timezone.utc).isoformat()
        else:
            entry["modified_at"] = None
        if entry.get("sha256"):
            files_by_hash[entry["sha256"]].append(entry)
        if entry["status"] not in READABLE:
            continue
        try:
            for chunk in update_document(root, entry, options, probe_pypdf):
                location = {"file_id": entry["file_id"], "chunk_id": chunk["id"]}
                chunks_by_hash[chunk["content_sha256"]].append(location)
                for unit in chunk["units"]:
                    units_by_hash[unit["sha256"]].append({**location, "lines": unit["lines"]})
        except (OSError, ValueError, KeyError, TypeError) as error:
            entry["status_index"] = "failed"
            entry["warnings"].append("章节索引生成失败，L3 仍可读取 (" + type(error).__name__ + ")。")
    duplicate_files = []
    for digest, group in files_by_hash.items():
        if len(group) > 1:
            canonical, *copies = group
            duplicate_files.append({"sha256": digest, "file_ids": [entry["file_id"] for entry in group]})
            for copy in copies:
                copy["duplicate_of"] = canonical["file_id"]
    duplicates = {"files": duplicate_files}
    for name, groups in (("chunks", chunks_by_hash), ("blocks", units_by_hash)):
        duplicates[name] = [{"sha256": digest, "locations": locations}
                            for digest, locations in groups.items() if len(locations) > 1]
    atomic_bytes(root / "duplicates.json", json_bytes(duplicates))
    manifest["index"] = "INDEX.md"
    manifest["duplicates"] = {"path": "duplicates.json", "file_groups": len(duplicates["files"]),
                              "chunk_groups": len(duplicates["chunks"]), "block_groups": len(duplicates["blocks"])}
    manifest["token_method"] = TOKEN_METHOD
    manifest["index_counts"] = {
        status: sum(entry.get("status_index") == status for entry in manifest["entries"])
        for status in ("built", "cached", "failed")
    }
    atomic_bytes(root / "INDEX.md", global_markdown(root, manifest))


def global_markdown(root, manifest):
    lines = ["# 资料索引", "", "按主题定位文件，先打开 L2 章节索引，再按行号或分块 ID 读取 L3。",
             f"Token 为 {TOKEN_METHOD} 估算。", "",
             "[机器清单](manifest.json) · [重复文件与重复分块](duplicates.json)", ""]
    groups = defaultdict(list)
    attention = []
    for entry in manifest["entries"]:
        if entry["status"] not in READABLE or entry["warnings"]:
            attention.append(entry)
        if entry["status"] in READABLE:
            for topic in entry.get("topics", ["未分类"]):
                groups[topic].append(entry)
    for topic, entries in sorted(groups.items()):
        lines += ["## " + topic, ""]
        for entry in entries:
            label = md_text(entry["display_path"])
            kind, location = display_locations(entry)
            target = location if kind == "artifact" else os.path.relpath(location, root)
            sections = md_link("L2 章节", entry["sections"]) + " · " if entry.get("sections") else ""
            quantity = f'约 {entry["tokens"]:,} tokens' if entry["tokens"] is not None else "Token 未估算"
            if entry.get("token_sampled"):
                quantity += "（抽样）"
            duplicate = " · 重复文件" if entry.get("duplicate_of") else ""
            lines.append(f'- **{label}** · {quantity}{duplicate} · {sections}' + md_link("L3 正文或数据", target))
            lines.append("  " + md_text(entry.get("overview", "")))
        lines.append("")
    if attention:
        lines.extend(["## 待核对", ""])
        for entry in attention:
            reason = ", ".join(str(part) for part in [
                entry.get("error"), entry.get("reason"), *entry["warnings"],
            ] if part)
            lines.append(f'- {md_text(entry["display_path"])} · {md_text(reason or entry["status"])}')
        lines.append("")
    return ("\n".join(lines) + "\n").encode()
