#!/usr/bin/env python3
"""Convert local files into an indexed, reusable AI-reading bundle."""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
from time import time_ns
from uuid import uuid4

from backends import IMAGE_SUFFIXES, ConversionError, convert, dependencies, engine_identity
from context_index import add_workspace_indexes
from context_text import TOKEN_METHOD
from reading import reading_plan
from routes import DOCUMENTS, ZIP_INPUTS, guard_zip, is_direct, route
from workbook import WORKBOOK_PACKAGES

MIB = 1024 * 1024
OWNER = ".file-to-ai"
SKIP_DIRS = {"node_modules", "vendor", "__pycache__"}
# The conversion payload contract is unchanged from v1. Bump this key when
# conversion semantics change; Workspace-only changes use INDEX_REVISION.
CONVERSION_CACHE_REVISION = "68e300db83a98a5be72f664529f86b9865525147d5b0cd6359fa208415b6d39d"


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=True, indent=2)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def managed_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"unsafe output directory: {path}")


def prepare_output(output):
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = output / OWNER
    if not marker.exists() and any(output.iterdir()) and not marker.exists():
        raise ValueError("choose an empty directory dedicated to file-to-ai output")
    managed_directory(marker)
    managed_directory(output / "items")


def walk_inputs(directory, output, recursive):
    def raise_walk_error(error):
        raise error

    for root, dirs, files in os.walk(directory, onerror=raise_walk_error, followlinks=False):
        parent = Path(root)
        dirs[:] = sorted(
            name for name in dirs
            if recursive and not name.startswith(".") and name not in SKIP_DIRS
            and not (parent / name).is_symlink() and parent / name != output
            and not (parent / name / OWNER).exists()
        )
        for name in sorted(files):
            path = parent / name
            if not name.startswith(".") and not path.is_symlink() and path.is_file():
                yield path


def collect(inputs, output, recursive):
    seen = set()
    for raw in inputs:
        try:
            candidate = Path(raw).expanduser()
            if candidate.is_symlink():
                raise ValueError("symbolic links are skipped")
            source = candidate.resolve(strict=True)
            if source.is_relative_to(output) or (source.is_dir() and (source / OWNER).exists()):
                raise ValueError("input points to a managed output directory")
            if source.is_dir():
                paths = walk_inputs(source, output, recursive)
            elif source.is_file():
                paths = [source]
            else:
                raise ValueError("input is not a regular file or directory")
            for path in paths:
                if path not in seen:
                    seen.add(path)
                    yield path, None
        except (OSError, ValueError, RuntimeError) as error:
            yield raw, str(error)


def artifact_set(folder, main):
    if main.is_symlink() or not main.is_file():
        raise ConversionError("converter did not produce Markdown")
    with main.open(encoding="utf-8") as handle:
        # Read whole output to reject invalid UTF-8, but bound retained text.
        nonblank = False
        while block := handle.read(MIB):
            nonblank |= bool(block.strip())
    if not nonblank:
        raise ConversionError("converter produced empty Markdown")

    artifacts = {"markdown": main.relative_to(folder).as_posix(),
                 "structured": [], "images": [], "integrity": {}}
    for root, dirs, files in os.walk(folder):
        root = Path(root)
        if any((root / name).is_symlink() for name in dirs):
            raise ConversionError("unexpected symbolic link in converter output")
        for name in sorted(files):
            path = root / name
            if path.is_symlink() or not path.is_file():
                raise ConversionError("unexpected file in converter output")
            relative = path.relative_to(folder).as_posix()
            suffix = path.suffix.lower()
            if suffix in {".csv", ".json"}:
                artifacts["structured"].append(relative)
            elif suffix in IMAGE_SUFFIXES:
                artifacts["images"].append(relative)
            else:
                continue
            artifacts["integrity"][relative] = digest(path)
    artifacts["integrity"][artifacts["markdown"]] = digest(main)
    return artifacts


def get_cached(bucket):
    for folder in sorted(bucket.iterdir(), reverse=True):
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            metadata = folder / "artifacts.json"
            if metadata.is_symlink():
                continue
            saved = json.loads(metadata.read_text(encoding="utf-8"))
            relative = [saved["markdown"], *saved["structured"], *saved["images"]]
            if not relative or set(relative) != set(saved["integrity"]):
                continue
            for name in relative:
                path = folder / name
                if (not path.is_file() or path.resolve() != path
                        or not path.is_relative_to(folder) or ".." in Path(name).parts
                        or digest(path) != saved["integrity"][name]):
                    break
            else:
                return folder, saved
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def engine_settings(engine, settings, suffix):
    if engine == "workbook":
        return {"cached_values": settings.cached_values}
    config = {}
    if engine == "docling":
        config.update(artifacts=str(settings.docling_artifacts), formulas=settings.formulas and suffix == ".pdf")
    if engine == "mineru":
        config.update(language=settings.mineru_language, expanded_limit=settings.expanded_limit)
    if engine in {"docling", "mineru"}:
        config["allow_model_downloads"] = settings.allow_model_downloads
    return config


def bucket_for(output, engine, identity, item, settings, suffix):
    key = json.dumps([CONVERSION_CACHE_REVISION, suffix, item["sha256"], engine, identity,
                      engine_settings(engine, settings, suffix)], sort_keys=True)
    directory = output / "items" / sha256(key.encode("utf-8")).hexdigest()
    managed_directory(directory)
    return directory


def complete(item, engine, package, output, cached):
    folder, saved = package
    relative = folder.relative_to(output)
    item.update(status="cached" if cached else "converted", backend=engine,
                markdown=(relative / saved["markdown"]).as_posix(),
                body_sha256=saved["integrity"][saved["markdown"]],
                structured=[(relative / path).as_posix() for path in saved["structured"]],
                images=[(relative / path).as_posix() for path in saved["images"]],
                asset_sha256={(relative / path).as_posix(): saved["integrity"][path]
                              for path in saved["structured"] + saved["images"]})
    if engine in {"markitdown", "pypdf"} and Path(item["source"]).suffix.lower() == ".pdf":
        item["warnings"].append("Text-layer extraction only; OCR, reading order, formulas, and figures may be missing")
    if engine == "html-text":
        item["warnings"].append("HTML text fallback; links, images, and table structure may be missing")
    if engine == "workbook" and Path(item["source"]).suffix.lower() == ".xls":
        item["warnings"].append("Legacy XLS export uses saved values; formula expressions are unavailable")


def process_document(source, item, output, inventory, settings):
    suffix = source.suffix.lower()
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=output) as temporary:
        work = Path(temporary)
        snapshot = work / ("source" + suffix)
        # Converters only receive a private copy. Detect changes during the copy.
        shutil.copyfile(source, snapshot)
        if digest(snapshot) != item["sha256"]:
            raise ConversionError("source changed during conversion; rerun on a stable copy")
        if suffix in ZIP_INPUTS:
            guard_zip(snapshot, settings.expanded_limit)
        candidates, item["route_reason"] = route(snapshot, settings.profile)
        for engine in candidates:
            identity = engine_identity(engine, suffix, inventory)
            attempt = {"backend": engine}
            item["attempts"].append(attempt)
            if not identity:
                attempt["status"] = "unavailable"
                attempt["detail"] = f'missing {WORKBOOK_PACKAGES.get(suffix, engine)}'
                continue
            bucket = bucket_for(output, engine, identity, item, settings, suffix)
            cached = None if settings.refresh else get_cached(bucket)
            if cached:
                attempt["status"] = "cached"
                complete(item, engine, cached, output, cached=True)
                return
            with tempfile.TemporaryDirectory(prefix="engine-", dir=work) as intermediate:
                stage = Path(intermediate)
                result = stage / "result"
                try:
                    main = convert(engine, identity, snapshot, result, stage, settings)
                    artifacts = artifact_set(result, main)
                    if engine == "docling" and not artifacts["structured"]:
                        raise ConversionError("Docling did not produce structured JSON")
                    write_json(result / "artifacts.json", artifacts)
                    destination = bucket / f"{time_ns()}-{uuid4().hex}"
                    result.rename(destination)
                except Exception as error:
                    attempt.update(status="failed", detail=error_description(error))
                    continue
                attempt["status"] = "converted"
                complete(item, engine, (destination, artifacts), output, cached=False)
                return
    item.update(status="failed", error="all eligible converters were unavailable or failed")


def error_description(error):
    # Parser exception strings may contain excerpts, credentials, or URLs.
    if isinstance(error, ConversionError):
        return str(error)
    return type(error).__name__


def process(source, output, inventory, settings):
    item = {"source": str(source), "attempts": [], "warnings": []}
    suffix = source.suffix.lower()
    try:
        source_stat = source.stat()
        size = source_stat.st_size
        item["bytes"] = size
        item["mtime_ns"] = source_stat.st_mtime_ns
        if not is_direct(source) and suffix not in DOCUMENTS:
            item.update(status="skipped", reason="unsupported file type")
            if size <= settings.max_size_mib * MIB:
                item["sha256"] = digest(source)
            return item
        if size > settings.max_size_mib * MIB:
            raise ConversionError("file exceeds --max-size-mib")
        item["sha256"] = digest(source)
        if is_direct(source):
            item.update(status="direct", backend="direct", read_from=str(source),
                        route_reason="source is already readable")
        else:
            process_document(source, item, output, inventory, settings)
    except Exception as error:
        item.update(status="failed", error=error_description(error))
    return item


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="*", help="local files and directories")
    parser.add_argument("-o", "--output", type=Path, help="dedicated output directory (required)")
    parser.add_argument("--check", action="store_true", help="list discovered CLI and Python dependencies")
    parser.add_argument("--profile", choices=["auto", "simple", "layout", "research"], default="auto")
    parser.add_argument("--no-recursive", dest="recursive", action="store_false")
    parser.add_argument("--refresh", action="store_true", help="rebuild without reusing cached output")
    parser.add_argument("--cached-values", action="store_true", help="read stored formula results in XLSX/XLSM")
    parser.add_argument("--formulas", action="store_true", help="enable Docling's PDF formula enrichment")
    parser.add_argument("--mineru-language", default="ch", help="OCR language for legacy MinerU 2.x/3.x")
    parser.add_argument("--docling-artifacts", type=Path, help="local Docling model directory")
    parser.add_argument("--allow-model-downloads", action="store_true", help="permit model downloads by local converters")
    parser.add_argument("--timeout", type=positive_int, default=300, help="seconds per external converter")
    parser.add_argument("--max-size-mib", type=positive_int, default=256, help="max size per source")
    parser.add_argument("--index-max-mib", type=positive_int, default=8, help="max size for section indexing")
    parser.add_argument("--chunk-tokens", type=positive_int, default=700, help="soft token target per chunk")
    parser.add_argument("--summaries", action="store_true", help="save separate extractive summaries")
    settings = parser.parse_args()
    inventory = dependencies()
    if settings.check:
        inventory["context"] = {"workspace": "stdlib", "search": "stdlib", "export": "stdlib",
                                "read": "stdlib", "token_method": TOKEN_METHOD, "optional_summary": "extractive"}
        print(json.dumps(inventory, indent=2))
        return 0
    if not settings.inputs or settings.output is None:
        parser.error("provide one or more local paths and --output")
    output = settings.output.expanduser().resolve()
    settings.expanded_limit = 4 * settings.max_size_mib * MIB
    if settings.docling_artifacts:
        settings.docling_artifacts = settings.docling_artifacts.expanduser().resolve()
    try:
        prepare_output(output)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    manifest = {"schema_version": 2, "profile": settings.profile, "entries": []}
    for source, issue in collect(settings.inputs, output, settings.recursive):
        if issue:
            manifest["entries"].append({"source": str(source), "status": "failed", "error": issue})
        else:
            manifest["entries"].append(process(source, output, inventory, settings))
    statuses = ("converted", "cached", "direct", "skipped", "failed")
    counts = {status: sum(item["status"] == status for item in manifest["entries"]) for status in statuses}
    manifest["counts"] = counts
    add_workspace_indexes(output, manifest, settings, bool(inventory["packages"]["pypdf"]))
    write_json(output / "manifest.json", manifest)
    print(json.dumps({"manifest": str(output / "manifest.json"), "index": str(output / "INDEX.md"), **counts,
                      "index_counts": manifest["index_counts"], "reading": reading_plan(manifest["entries"])}))
    if counts["failed"] or manifest["index_counts"]["failed"] or not any(
        counts[status] for status in ("converted", "cached", "direct")
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
