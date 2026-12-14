"""Adapters for independently installed conversion programs."""

from html.parser import HTMLParser
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
import os
import shutil
import signal
import stat
import subprocess
import sys
from zipfile import ZipFile

from routes import IMAGES, OFFICE, guard_zip
from workbook import WORKBOOK_PACKAGES, convert_workbook

IMAGE_SUFFIXES = IMAGES | {".gif", ".svg", ".avif", ".emf", ".wmf", ".jbig2", ".jp2"}
OOXML_MEDIA = {".docx": "word/media/", ".pptx": "ppt/media/",
               ".xlsx": "xl/media/", ".xlsm": "xl/media/"}


class ConversionError(Exception):
    pass


def dependencies():
    inventory = {"python": sys.version.split()[0], "packages": {}, "commands": {}}
    for package in ("openpyxl", "xlrd", "pypdf"):
        try:
            inventory["packages"][package] = version(package)
        except PackageNotFoundError:
            inventory["packages"][package] = None
    for name in ("markitdown", "docling", "mineru-kit", "mineru"):
        command = shutil.which(name)
        if command is None:
            inventory["commands"][name] = None
            continue
        path = Path(command).absolute()
        info = path.stat()
        inventory["commands"][name] = {"path": str(path), "size": info.st_size, "mtime_ns": info.st_mtime_ns}
    return inventory


def engine_identity(engine, suffix, inventory):
    if engine == "html-text":
        return {"python": inventory["python"]}
    if engine in {"workbook", "pypdf"}:
        name = WORKBOOK_PACKAGES[suffix] if engine == "workbook" else engine
        installed = inventory["packages"][name]
        return {"package": name, "version": installed} if installed else None
    commands = inventory["commands"]
    if engine == "mineru" and commands["mineru-kit"]:
        return commands["mineru-kit"]
    return commands[engine]


def execute(args, work, settings):
    env = os.environ.copy()
    for name in ("MINERU_API_URL", "MINERU_API_KEY", "MARKITDOWN_DOCINTEL_ENDPOINT"):
        env.pop(name, None)
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["MINERU_TELEMETRY_DISABLED"] = "1"
    if not settings.allow_model_downloads:
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", MINERU_MODEL_SOURCE="local")
    with (work / "engine.log").open("wb") as log:
        process = subprocess.Popen(
            args, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, start_new_session=(os.name == "posix"),
        )
        try:
            code = process.wait(timeout=settings.timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
            raise ConversionError(f"converter timed out after {settings.timeout}s") from error
    if code:
        raise ConversionError(f"converter exited with status {code}; check installation, models, and input")


def safe_unpack_mineru(archive_path, output, expanded_limit):
    guard_zip(archive_path, expanded_limit)
    total = 0
    with ZipFile(archive_path) as archive:
        for member in archive.infolist():
            name = PurePosixPath(member.filename)
            if (name.is_absolute() or ".." in name.parts or "\\" in member.filename
                    or ":" in member.filename or stat.S_ISLNK(member.external_attr >> 16)):
                raise ConversionError("unexpected path in MinerU ZIP")
            if member.is_dir() or not name.parts:
                continue
            if name.suffix.lower() not in IMAGE_SUFFIXES | {".md", ".json"}:
                continue
            target = output.joinpath(*name.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("xb") as dest:
                while block := source.read(1024 * 1024):
                    total += len(block)
                    if total > expanded_limit:
                        raise ConversionError("MinerU export exceeds expanded size limit")
                    dest.write(block)


def mineru_convert(command, source, output, work, settings):
    if Path(command).name.lower() in {"mineru-kit", "mineru-kit.exe"}:
        archive = work / "result.zip"
        options = ["--pages", "all"] if source.suffix == ".pdf" else []
        execute([command, "parse", str(source), "-o", str(archive), "--format", "zip",
                 "--tier", "standard", *options], work, settings)
        safe_unpack_mineru(archive, output, settings.expanded_limit)
    else:
        # MinerU 2.x/3.x CLI. A 4.x install should expose mineru-kit.
        execute([command, "-p", str(source), "-o", str(output), "-b", "pipeline",
                 "-m", "auto", "-l", settings.mineru_language], work, settings)
        # Legacy builds also produce an original PDF and diagnostic copies.
        for path in output.rglob("*"):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() not in IMAGE_SUFFIXES | {".md", ".json"}:
                path.unlink()
    documents = sorted(output.rglob("*.md"))
    if len(documents) != 1:
        raise ConversionError("MinerU did not produce exactly one Markdown document")
    return documents[0]


def copy_office_images(source, output):
    prefix = OOXML_MEDIA[source.suffix]
    with ZipFile(source) as archive:
        for member in archive.infolist():
            path = PurePosixPath(member.filename)
            if (not member.filename.startswith(prefix) or len(path.parts) != 3
                    or "\\" in path.name or ":" in path.name or path.suffix.lower() not in IMAGE_SUFFIXES):
                continue
            directory = output / "office-media"
            directory.mkdir(exist_ok=True)
            with archive.open(member) as handle, (directory / path.name).open("xb") as target:
                shutil.copyfileobj(handle, target)


class HTMLText(HTMLParser):
    SKIP = {"script", "style", "template", "noscript", "svg"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in {"p", "div", "br", "tr", "section", "article"}:
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if not self.hidden and tag in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def convert(engine, identity, source, output, work, settings):
    output.mkdir()
    main = output / "document.md"
    if engine == "workbook":
        main = convert_workbook(source, output, settings.cached_values)
        if source.suffix in OOXML_MEDIA:
            copy_office_images(source, output)
        return main
    if engine == "pypdf":
        from pypdf import PdfReader
        with main.open("w", encoding="utf-8") as target:
            pages_with_text = 0
            for index, page in enumerate(PdfReader(source).pages, 1):
                content = (page.extract_text() or "").strip()
                if content:
                    pages_with_text += 1
                    target.write(f"## Page {index}\n\n{content}\n\n")
            if not pages_with_text:
                raise ConversionError("PDF has no extractable text")
        return main
    if engine == "html-text":
        parser = HTMLText()
        parser.feed(source.read_text(encoding="utf-8-sig"))
        parser.close()
        main.write_text("".join(parser.parts).strip() + "\n", encoding="utf-8")
        return main

    command = identity["path"]
    if engine == "mineru":
        main = mineru_convert(command, source, output, work, settings)
    elif engine == "markitdown":
        execute([command, str(source), "-o", str(main)], work, settings)
    elif engine == "docling":
        flags = ["--enrich-formula"] if source.suffix == ".pdf" and settings.formulas else []
        if settings.docling_artifacts:
            flags.extend(["--artifacts-path", str(settings.docling_artifacts)])
        execute([command, "--to", "md", "--to", "json", "--image-export-mode", "referenced",
                 "--output", str(output), *flags, str(source)], work, settings)
        main = output / f"{source.stem}.md"

    if source.suffix in OFFICE:
        copy_office_images(source, output)
    return main
