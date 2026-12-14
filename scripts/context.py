#!/usr/bin/env python3
"""Search a file-to-ai workspace and export task-specific context."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from context_index import (
    READABLE, display_locations, json_bytes, load_document, local_reference,
    md_link, md_text, read_body_path, references, safe_workspace_path,
)
from context_text import (
    DATA_EXTENSIONS, IMAGE, MIB, PROSE_EXTENSIONS, TOKEN_METHOD, blocks, estimate, estimate_file, words,
)
from reading import DEFAULT_BUDGET, read_context
from retrieval import rank_chunks, verified_spans

RASTER = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}
DATA_BYTES_MAX = 4 * MIB


@dataclass
class Match:
    entry: dict
    chunk: dict
    score: int


def workspace(path):
    root = path.expanduser().resolve(strict=True)
    if not (root / ".file-to-ai").is_dir():
        raise ValueError("use a locally generated file-to-ai Workspace directory")
    manifest = json.loads(safe_workspace_path(root, "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 2:
        raise ValueError("rerun convert.py to build the current Workspace index")
    return root, manifest


def catalog(root, manifest):
    return [(entry, load_document(root, entry)) for entry in manifest["entries"] if entry.get("sections_json")]


def ranked(documents, query, root=None, *, unavailable=None):
    return [Match(*row) for row in rank_chunks(documents, query, root, unavailable=unavailable)]


def ranked_data(documents, query):
    query_terms = set(words(query))
    matches = []
    for entry, document in documents:
        file_terms = set(words(entry["display_path"]))
        for dataset in document["source_data"]:
            terms = set(words(dataset["label"]))
            if score := 2 * len(query_terms & file_terms) + 4 * len(query_terms & terms):
                matches.append((score, entry, dataset))
    return sorted(matches, key=lambda item: (-item[0], item[1]["display_path"], item[2]["label"]))


def locator(entry, chunk):
    return {
        "id": chunk["id"], "path": entry["display_path"], "file_sha256": entry["sha256"],
        "section": chunk["section"], "lines": chunk["lines"], "source_pages": chunk["source_pages"],
        "index": entry["sections"] + "#" + chunk["id"], "tokens": chunk["tokens"],
    }


def render_locator(location):
    section = " / ".join(location["section"]) or "正文"
    pages = " · 原始页 " + ", ".join(map(str, location["source_pages"])) if location["source_pages"] else ""
    return (f'{md_text(location["path"])} · {md_text(section)} · '
            f'L3 行 {location["lines"][0]}–{location["lines"][1]}{pages} · {location["id"]}')


def read_span(root, entry, chunk):
    path = read_body_path(root, entry)
    (_, body), = verified_spans(root, entry, [chunk])
    return path, body


def search(documents, query, limit, root=None):
    chunks = [{"type": "section", **locator(match.entry, match.chunk),
               "score": match.score, "keywords": match.chunk["keywords"]}
              for match in ranked(documents, query, root)]
    datasets = [{
        "type": "data", "path": entry["display_path"], "label": dataset["label"],
        "index": entry["sections"], "score": score,
        **{key: dataset[key] for key in ("rows", "max_columns", "visibility") if key in dataset},
    } for score, entry, dataset in ranked_data(documents, query)]
    return sorted(chunks + datasets, key=lambda row: -row["score"])[:limit]


def show(root, documents, ids):
    requested = set(ids)
    locations = {chunk["id"]: (entry, chunk) for entry, doc in documents for chunk in doc["chunks"]
                 if chunk["id"] in requested}
    if missing := requested - locations.keys():
        raise ValueError("unknown chunk ID(s): " + ", ".join(sorted(missing)))
    for chunk_id in ids:
        entry, chunk = locations[chunk_id]
        _, body = read_span(root, entry, chunk)
        print(f"## {render_locator(locator(entry, chunk))}\n\n{body}", end="\n\n")


def upload_excerpt(entry, text):
    suffix = Path(entry["source"]).suffix.lower()
    if entry["backend"] != "direct" or suffix in PROSE_EXTENSIONS:
        return text
    # Standalone source code keeps its original indentation and line boundaries.
    longest = max((len(run) for run in re.findall(r"\x60+", text)), default=0)
    fence = chr(96) * max(3, longest + 1)
    language = re.sub(r"[^a-zA-Z0-9]", "", suffix)
    boundary = "" if text.endswith("\n") else "\n"
    return f"{fence}{language}\n{text}{boundary}{fence}\n"


def prepare_images(root, body_path, text, entry, direct_images, known_assets, max_bytes, enabled):
    assets, omitted = {}, []
    if entry["backend"] == "direct" and Path(entry["source"]).suffix.lower() not in PROSE_EXTENSIONS:
        return text, assets, omitted, 0
    allowed = {safe_workspace_path(root, name) for name in entry.get("images", [])}
    if entry["backend"] == "direct":
        allowed = direct_images
    used = 0

    def rewrite(match):
        nonlocal used
        raw = references(match)
        target = local_reference(body_path.parent, raw)
        if target is None:
            # External links and embedded data URIs are never fetched. Report the reference
            # without repeating credentials or an entire inline image in the report.
            omitted.append({"reason": "external_or_inline_image", "reference": "external or inline"})
            if raw.casefold().startswith("data:"):
                return "[内嵌图片见源文档]"
            return match[0]
        if not enabled or target not in allowed or target.suffix.lower() not in RASTER or not target.is_file():
            omitted.append({"reason": ("image_export_disabled" if not enabled else "image_unavailable_or_unsupported"),
                            "reference": Path(raw).name[:160]})
            return match[0]
        key = "assets/" + sha256(str(target).encode()).hexdigest()[:24] + target.suffix.lower()
        if key not in known_assets and key not in assets:
            size = target.stat().st_size
            if used + size > max_bytes:
                omitted.append({"reason": "image_bytes_limit", "reference": target.name})
                return match[0]
            relative = target.relative_to(root).as_posix() if target.is_relative_to(root) else ""
            expected = entry.get("asset_sha256", {}).get(relative)
            if expected is None:
                with target.open("rb") as handle:
                    expected = file_digest(handle, "sha256").hexdigest()
            assets[key] = (target, size, expected)
            used += size
        group = next(index for index, value in enumerate(match.groups(), 1) if value is not None)
        a, b = match.span(group)
        start = match.start()
        return match[0][:a - start] + key + match[0][b - start:]

    # Reference syntax inside code and display math is literal source content.
    lines = text.splitlines(keepends=True)
    fragments = []
    cursor = 0
    for start, end, kind, _ in blocks(lines):
        fragments.extend(lines[cursor:start])
        block = "".join(lines[start:end])
        fragments.append(block if kind in {"code", "formula"} else IMAGE.sub(rewrite, block))
        cursor = end
    fragments.extend(lines[cursor:])
    return "".join(fragments), assets, omitted, used


def export_intro(task):
    return "# 任务上下文\n\n## 用户任务\n\n" + task.rstrip() + "\n\n## 选入的资料\n\n"


def export_footer(omitted):
    return f"\n## 覆盖情况\n\n有省略：{'是' if omitted else '否'}。详细排除项目见同名 .report.json。\n"


def write_export(path, content, data_files, image_files, report):
    report_path = path.with_suffix(".report.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    if any(candidate.exists() or candidate.is_symlink() for candidate in (path, report_path)):
        raise ValueError("export or report already exists; choose a new filename")
    with tempfile.TemporaryDirectory(prefix=".export-", dir=path.parent) as temporary:
        stage = Path(temporary)
        archive_path = stage / "bundle.zip"
        with ZipFile(archive_path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("CONTEXT.md", content)
            for name, payload in data_files.items():
                archive.writestr(name, payload)
            for name, (file, size, expected) in image_files.items():
                with file.open("rb") as handle:
                    payload = handle.read(size + 1)
                if len(payload) != size or sha256(payload).hexdigest() != expected:
                    raise ValueError("an image changed during Export; rerun Workspace or Export")
                archive.writestr(name, payload)
        sidecar = stage / "report.json"
        sidecar.write_bytes(json_bytes(report))
        # Publish without replacing existing files, even for concurrent exports.
        os.link(sidecar, report_path)
        try:
            os.link(archive_path, path)
        except OSError:
            report_path.unlink()
            raise
    return report_path


def export(root, manifest, documents, options):
    path = options.output.expanduser().absolute()
    if path.suffix.lower() != ".zip":
        raise ValueError("Export output must end in .zip")
    intro = export_intro(options.task)
    reserved = max(estimate(intro + export_footer(flag)) for flag in (True, False))
    if reserved > options.budget:
        raise ValueError("budget cannot hold the task and required context notes")
    query = options.query or options.task
    unavailable = set()
    sections = ranked(documents, query, root, unavailable=unavailable)
    datasets = [row for row in ranked_data(documents, query) if row[1]["file_id"] not in unavailable]
    selected, omitted, asset_omissions, data_selected = [], [], [], []
    parts, data_files, image_files = [], {}, {}
    raw_images = {Path(entry["source"]) for entry in manifest["entries"]
                  if Path(entry["source"]).is_absolute() and Path(entry["source"]).suffix.lower() in RASTER
                  and "sha256" in entry}
    # Text estimate is additive across these newline-delimited Markdown fragments.
    remaining = options.budget - reserved
    image_remaining = options.max_image_mib * MIB
    section_hashes, data_hashes = set(), set()
    matched_ids = {match.entry["file_id"] for match in sections}
    matched_ids.update(entry["file_id"] for _, entry, _ in datasets)

    def add_section(match):
        nonlocal remaining, image_remaining
        entry, chunk = match.entry, match.chunk
        location = locator(entry, chunk)
        identity = chunk["content_sha256"]
        if identity in section_hashes:
            omitted.append({**location, "reason": "duplicate_content"})
            return
        try:
            body_path, text = read_span(root, entry, chunk)
            text, assets, excluded, used = prepare_images(
                root, body_path, text, entry, raw_images, image_files, image_remaining, not options.no_images,
            )
        except (OSError, ValueError):
            omitted.append({**location, "reason": "source_changed_or_unreadable"})
            return
        citation = f'\n### {render_locator(location)}\n\n源文件 SHA-256 {location["file_sha256"]}\n\n'
        fragment = citation + upload_excerpt(entry, text).rstrip("\r\n") + "\n\n"
        cost = estimate(fragment)
        if cost > remaining:
            omitted.append({**location, "reason": "token_budget", "required_tokens": cost, "remaining_tokens": remaining})
            return
        parts.append(fragment)
        remaining -= cost
        image_remaining -= used
        selected.append({**location, "score": match.score, "cost": cost})
        image_files.update(assets)
        asset_omissions.extend({"id": chunk["id"], **item} for item in excluded)
        section_hashes.add(identity)

    def add_data(entry, dataset):
        nonlocal remaining
        location = {"path": entry["display_path"], "file_sha256": entry["sha256"],
                    "label": dataset["label"], "index": entry["sections"], "type": "data"}
        if not options.include_data:
            omitted.append({**location, "reason": "data_not_requested"})
            return
        try:
            candidate = read_body_path(root, entry) if dataset.get("source") else safe_workspace_path(root, dataset["path"])
            if candidate.stat().st_size > DATA_BYTES_MAX:
                omitted.append({**location, "reason": "data_attachment_size_limit", "bytes": candidate.stat().st_size})
                return
            with candidate.open("rb") as handle:
                payload = handle.read(DATA_BYTES_MAX + 1)
            if len(payload) > DATA_BYTES_MAX:
                raise ValueError("data file exceeded size limit")
            text = payload.decode("utf-8-sig")
            identity = sha256(payload).hexdigest()
            expected = entry["sha256"] if dataset.get("source") else entry.get("asset_sha256", {}).get(dataset["path"])
            if expected != identity:
                raise ValueError("source changed after indexing")
        except (OSError, ValueError):
            omitted.append({**location, "reason": "data_changed_or_unreadable"})
            return
        if identity in data_hashes:
            omitted.append({**location, "reason": "duplicate_data"})
            return
        suffix = candidate.suffix.lower()
        if suffix not in DATA_EXTENSIONS:
            omitted.append({**location, "reason": "unsupported_data_type"})
            return
        member = "data/" + identity[:24] + suffix
        citation = (f'\n### {md_text(entry["display_path"])} · {md_text(dataset["label"])}\n\n'
                    + md_link("数据附件", member) + f'\n\n源文件 SHA-256 {entry["sha256"]}\n\n')
        data_tokens = estimate(text)
        cost = estimate(citation) + data_tokens
        if cost > remaining:
            omitted.append({**location, "reason": "token_budget", "required_tokens": cost, "remaining_tokens": remaining})
            return
        data_files[member] = payload
        parts.append(citation)
        data_selected.append({**location, "member": member, "tokens": data_tokens, "cost": cost})
        data_hashes.add(identity)
        remaining -= cost

    candidates = [(match.score, 0, match) for match in sections]
    candidates.extend((score, 1, (entry, info)) for score, entry, info in datasets)
    for _, kind, match in sorted(candidates, key=lambda value: (-value[0], value[1])):
        if kind == 0:
            add_section(match)
        else:
            add_data(*match)

    matched_chunks = {match.chunk["id"] for match in sections}
    for entry, document in documents:
        if entry["file_id"] in matched_ids:
            omitted.extend({**locator(entry, chunk), "reason": "no_keyword_match"}
                           for chunk in document["chunks"] if chunk["id"] not in matched_chunks)

    other_files = []
    for entry in manifest["entries"]:
        if entry["file_id"] in matched_ids:
            continue
        if entry["file_id"] in unavailable:
            reason = "source_changed_or_unreadable"
        elif entry["status"] not in READABLE:
            reason = entry["status"]
        elif not entry.get("chunks"):
            reason = entry.get("index_mode", "unindexed")
        else:
            reason = "no_keyword_match"
        other_files.append({"path": entry["display_path"], "reason": reason, "warnings": entry["warnings"]})
    no_material = "\n未选入正文或附件。请查看导出报告。\n"
    if not (selected or data_selected) and estimate(no_material) <= remaining:
        parts.append(no_material)

    paths_used = {(location["path"], location["file_sha256"]) for location in selected + data_selected}
    included_images = {file for file, _, _ in image_files.values()}
    selected_sources = []
    for entry in manifest["entries"]:
        if (entry["display_path"], entry.get("sha256")) not in paths_used:
            continue
        selected_sources.append({"path": entry["display_path"], "warnings": entry["warnings"]})
        for relative in entry.get("images", []):
            asset = safe_workspace_path(root, relative)
            if asset not in included_images:
                asset_omissions.append({"path": entry["display_path"], "reference": asset.name,
                                        "reason": "image_not_in_selected_context"})
    content = intro + "".join(parts) + export_footer(bool(omitted or asset_omissions or other_files))
    total = estimate(content) + sum(info["tokens"] for info in data_selected)
    if total > options.budget:
        raise ValueError("estimated export exceeds token budget; output was not published")
    report = {
        "schema_version": 1, "task": options.task, "query": query,
        "token_method": TOKEN_METHOD, "budget": options.budget, "estimated_tokens": total,
        "content_tokens": estimate(content), "data_tokens": sum(info["tokens"] for info in data_selected),
        "sections": selected, "data": data_selected, "omitted": omitted, "unselected_files": other_files,
        "selected_sources": selected_sources,
        "image_members": sorted(image_files), "image_omissions": asset_omissions,
        "image_bytes": options.max_image_mib * MIB - image_remaining,
        "omission_counts": dict(Counter(item["reason"] for item in omitted + other_files + asset_omissions)),
    }
    report_path = write_export(path, content, data_files, image_files, report)
    return {"bundle": str(path), "report": str(report_path), "estimated_tokens": total,
            "budget": options.budget, "selected_sections": len(selected), "selected_data": len(data_selected),
            "omission_counts": report["omission_counts"]}


def positive_int(value):
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reader = commands.add_parser("read", help="choose full text, a file overview with sources, or focused excerpts")
    reader.add_argument("workspace", type=Path)
    reader.add_argument("query", nargs="?", default="", help="question or search terms for larger collections")
    reader.add_argument("--mode", choices=["auto", "full", "hybrid", "index"], default="auto")
    reader.add_argument("--budget", type=positive_int, default=DEFAULT_BUDGET,
                        help=f"estimated Markdown token budget (default {DEFAULT_BUDGET})")
    reader.add_argument("--limit", type=positive_int, default=5, help="maximum evidence groups for a search")
    reader.add_argument("--json", action="store_true")
    find = commands.add_parser("search", help="find related sections and datasets")
    find.add_argument("workspace", type=Path)
    find.add_argument("query")
    find.add_argument("--limit", type=positive_int, default=10)
    find.add_argument("--json", action="store_true", help="emit machine-readable matches")
    lookup = commands.add_parser("show", help="read the exact source span of one or more chunks")
    lookup.add_argument("workspace", type=Path)
    lookup.add_argument("ids", nargs="+")
    count = commands.add_parser("estimate", help="estimate text tokens from UTF-8, sampling large files")
    count.add_argument("file", type=Path)
    bundle = commands.add_parser("export", help="build a portable, budgeted ZIP and omission report")
    bundle.add_argument("workspace", type=Path)
    bundle.add_argument("--task", required=True)
    bundle.add_argument("--query", help="task-specific keywords when they differ from the full task")
    bundle.add_argument("--budget", type=positive_int, required=True)
    bundle.add_argument("--include-data", action="store_true")
    bundle.add_argument("--no-images", action="store_true")
    bundle.add_argument("--max-image-mib", type=positive_int, default=16)
    bundle.add_argument("-o", "--output", type=Path, required=True)
    options = parser.parse_args()
    try:
        if options.command == "estimate":
            print(json.dumps(estimate_file(options.file), ensure_ascii=False))
            return 0
        root, manifest = workspace(options.workspace)
        documents = catalog(root, manifest)
        if options.command == "read":
            result = read_context(root, manifest, documents, options)
            if options.json:
                print(json.dumps(result, ensure_ascii=False))
            else:
                markdown = result.pop("markdown")
                print(json.dumps(result, ensure_ascii=False))
                print(markdown, end="")
        elif options.command == "search":
            results = search(documents, options.query, options.limit, root)
            if options.json:
                print(json.dumps(results, ensure_ascii=False, indent=2))
            else:
                for item in results:
                    evidence = render_locator(item) if item["type"] == "section" else f'{item["path"]} · {item["label"]}'
                    print(f'{item["score"]:>3}  {evidence}\n     {item["index"]}')
        elif options.command == "show":
            show(root, documents, options.ids)
        elif options.command == "export":
            print(json.dumps(export(root, manifest, documents, options), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
