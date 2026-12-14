"""Deterministic token estimates, lexical terms, and loss-averse Markdown spans."""

from collections import Counter
from hashlib import sha256
import io
import re

TOKEN_METHOD = "utf8-lexical-v1"
MIB = 1024 * 1024
DATA_EXTENSIONS = {".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".ipynb"}
PROSE_EXTENSIONS = {"", ".txt", ".md", ".markdown", ".rst", ".adoc", ".log"}
WORD = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*|[\u3400-\u9fff]+", re.I | re.ASCII)
STOP = set("the a an and or is are of for in with to on by be as at it from this that was were section page".split())
TOKEN_PARTS = re.compile(r"[A-Za-z0-9]+|[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]+|[ \t]+|\r\n|\n|.", re.S)
CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
ATX = re.compile(r"^ {0,3}(#{1,6}) +(.+?)\s*#*\s*$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
PLAIN_HEADING = re.compile(r"^(?:第[一二三四五六七八九十百零\d]+[章节篇部]\s*.*|\d+(?:\.\d+)+(?:\.|\s)\s*\S.{0,126})$")
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
TEX_ENV = re.compile(r"^\s*\\begin\{([\w*]+)\}")
HTML_BLOCK = re.compile(r"^\s*<(table|pre|math|code|script|style|figure|details)(?=[\s>])", re.I)
TABLE_DIVIDER = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
IMAGE = re.compile(r'!\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))(?:\s+[^)\n]+)?\s*\)|<img\b[^>]*?\bsrc\s*=\s*["\']([^"\']+)["\'][^>]*>', re.I)
PAGE = re.compile(r"Page (\d+)$")
FORMULA = re.compile(r"\$\$|(?<!\\)\$[^\s$][^$\n]*\$|\\(?:\[|\(|frac\b|begin\{)|<math\b|[∑∫√∞∂∇≤≥≠]", re.I)
REQUIREMENT = re.compile(r"必须|不得|禁止|要求|约束|限制|验收|截止|截止日期|\b(?:must|required|shall|constraints?|deadline|acceptance)\b", re.I)
FACT = re.compile(r"(?:\b\d+(?:\.\d+)?\s*(?:%|ms|kg|USD|°C)\b|\d+(?:\.\d+)?\s*(?:%|元|毫秒|亿元)|\b\d{4}-\d{2}-\d{2}\b)")
TOPICS = {
    "要求与约束": REQUIREMENT,
    "研究与方法": re.compile(r"研究|论文|实验|文献|假设|方法|实验组|\b(?:study|experiment|research|methods?|abstract)\b", re.I),
    "数据与分析": re.compile(r"数据|统计|结果|样本|指标|\b(?:data|statistics|results|metrics?|datasets?)\b", re.I),
    "工程与实现": re.compile(r"代码|接口|部署|开发|测试|\b(?:api|software|implementation|tests?|deployment)\b", re.I),
    "项目与协作": re.compile(r"项目|计划|会议|进度|决策|\b(?:project|milestones?|meetings?|roadmap)\b", re.I),
    "财务与业务": re.compile(r"账务|财务|会计|税务|报表|预算|\b(?:accounting|finance|financial|revenue|budget)\b", re.I),
}


def estimate(text):
    total = 0
    for match in TOKEN_PARTS.finditer(text):
        segment = match.group()
        first = segment[0]
        length = len(segment)
        if first.isascii() and (first.isalnum() or first in " \t"):
            total += (length + 3) // 4
        elif CJK.match(first):
            total += (3 * length + 1) // 2
        elif first.isascii():
            total += 1
        else:
            total += len(segment.encode("utf-8"))
    return total


def load_bounded(path, limit):
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file exceeds the configured index reading limit")
    return data


def estimate_file(path, sample_bytes=64 * 1024):
    with path.open("rb") as handle:
        sample = handle.read(sample_bytes)
        size = handle.seek(0, 2)
    # A sample boundary may cut one UTF-8 character. No source bytes are exported here.
    text = sample.decode("utf-8-sig", errors="replace")
    scaled = (estimate(text) * size + len(sample) - 1) // len(sample) if sample else 0
    return {"tokens": scaled, "sample_bytes": len(sample), "bytes": size,
            "method": TOKEN_METHOD, "sampled": size > len(sample)}


def words(text):
    for match in WORD.finditer(text.casefold()):
        word = match.group()
        if word[0].isascii():
            if word not in STOP and 1 < len(word) <= 80:
                yield word
                if "_" in word or "-" in word:
                    yield from (part for part in re.split(r"[_-]", word) if len(part) > 1 and part not in STOP)
        else:
            if len(word) <= 8:
                yield word
            yield from (word[index:index + 2] for index in range(len(word) - 1))


def keywords(text, limit=12):
    return [term for term, _ in Counter(words(text)).most_common(limit)]


def flags(text):
    tags = []
    if REQUIREMENT.search(text):
        tags.append("requirement")
    if FORMULA.search(text):
        tags.append("formula")
    if FACT.search(text):
        tags.append("fact")
    return tags


def topic_labels(text):
    matches = [(name, sum(1 for _ in pattern.finditer(text))) for name, pattern in TOPICS.items()]
    return [name for name, count in sorted(matches, key=lambda match: -match[1])[:2] if count] or ["未分类"]


def heading_at(lines, index):
    line = lines[index].rstrip("\r\n")
    atx = ATX.match(line)
    if atx:
        return len(atx[1]), atx[2], index + 1
    if PLAIN_HEADING.fullmatch(line):
        return 2, line, index + 1
    if (line.strip() and index + 1 < len(lines) and not line.startswith((" ", "\t", "|"))
            and not line.lstrip().startswith(("- ", "> ", ">", "* ", "+ "))
            and not re.match(r"\d+[.)]\s", line)
            and (underline := SETEXT.fullmatch(lines[index + 1].rstrip("\r\n")))):
        return (1 if underline[1][0] == "=" else 2), line, index + 2
    return None


def protected_end(lines, index):
    line = lines[index].rstrip("\r\n")
    stripped = line.strip()
    fence = FENCE.match(line)
    if fence:
        delimiter = fence[1]
        closing = re.compile(r"^ {0,3}" + re.escape(delimiter[0]) + r"{" + str(len(delimiter)) + r",}\s*$")
        end = next((j + 1 for j in range(index + 1, len(lines)) if closing.fullmatch(lines[j].rstrip("\r\n"))), len(lines))
        return end, "code"
    if line.startswith(("    ", "\t")):
        end = index + 1
        while end < len(lines) and (not lines[end].strip() or lines[end].startswith(("    ", "\t"))):
            end += 1
        return end, "code"
    if stripped.startswith("$$") or stripped.startswith(r"\[") or TEX_ENV.match(line) or HTML_BLOCK.match(line):
        environment = TEX_ENV.match(line)
        html = HTML_BLOCK.match(line)
        if html:
            closer = "</" + html[1].casefold() + ">"
            tag = {"table": "table", "pre": "code", "code": "code", "math": "formula"}.get(html[1].casefold(), "html")
            first = line.casefold()
        elif environment:
            closer = r"\end{" + environment[1] + "}"
            tag, first = "formula", line[environment.end():]
        else:
            closer = "$$" if stripped.startswith("$$") else r"\]"
            tag, first = "formula", stripped[2:]
        end = index + 1
        if closer not in first:
            while end < len(lines):
                found = closer in (lines[end].casefold() if html else lines[end])
                end += 1
                if found:
                    break
        return end, tag
    if ("|" in line and (TABLE_DIVIDER.fullmatch(stripped) or stripped.startswith("|")
                         or (index + 1 < len(lines) and TABLE_DIVIDER.fullmatch(lines[index + 1].strip())))):
        end = index + 1
        while end < len(lines) and "|" in lines[end] and lines[end].strip() and not FENCE.match(lines[end]):
            end += 1
        return end, "table"
    return None


def blocks(lines):
    index = 0
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        protected = protected_end(lines, index)
        if protected:
            end, kind = protected
            yield index, end, kind, None
        elif heading := heading_at(lines, index):
            _, _, end = heading
            yield index, end, "heading", heading
        else:
            end = index + 1
            # Within an open paragraph Markdown requires a blank line before indented code.
            while end < len(lines) and lines[end].strip() and not heading_at(lines, end):
                if not lines[end].startswith(("    ", "\t")) and protected_end(lines, end):
                    break
                end += 1
            yield index, end, "paragraph", None
        index = end


def normal_anchor(text):
    return re.sub(r"\s+", " ", re.sub(r"[#*_~\x60]", "", text)).strip().casefold()


def content_digest(text):
    return sha256(text.replace("\r\n", "\n").strip().encode()).hexdigest()


def make_chunks(raw, file_id, target, markdown, pypdf=False, anchors=None):
    # LF/CRLF produce identical source byte offsets to the file. A UTF-8 BOM belongs to line 1.
    raw_lines = list(io.BytesIO(raw))
    lines = [line.decode("utf-8-sig" if index == 0 else "utf-8") for index, line in enumerate(raw_lines)]
    offsets = [0]
    for line in raw_lines:
        offsets.append(offsets[-1] + len(line))
    hierarchy, chunks, pending = [], [], []
    current_page = None
    running_tokens = 0

    def flush():
        if not pending:
            return
        start, end = pending[0][0], pending[-1][1]
        original = raw[offsets[start]:offsets[end]]
        content = "".join(lines[start:end])
        content_hash = content_digest(content)
        kinds = sorted(set(flags(content)) | {unit[2] for unit in pending if unit[2] != "heading"})
        pages = {current_page} if current_page else set()
        if not pages and anchors:
            for first, last, _ in pending:
                first_line = normal_anchor(lines[first])
                full = normal_anchor(" ".join(lines[first:last]))
                pages.update(anchors.get(full) or anchors.get(first_line, ()))
        titles = [title for _, title in hierarchy]
        fingerprint = sha256(("/".join(titles) + "\0" + content_hash).encode()).hexdigest()[:16]
        terms = keywords(content, 320)
        units = []
        for first, last, kind in pending:
            block = "".join(lines[first:last])
            if kind != "heading" and len(block.strip()) >= 24:
                units.append({"sha256": content_digest(block), "lines": [first + 1, last]})
        chunks.append({
            "id": file_id + "-" + fingerprint,
            "section": titles,
            "lines": [start + 1, end],
            "bytes": [offsets[start], offsets[end]],
            "source_pages": sorted(pages),
            "kinds": kinds,
            "tokens": estimate(content),
            "keywords": terms[:12],
            "terms": terms,
            "content_sha256": content_hash,
            "span_sha256": sha256(original).hexdigest(),
            "units": units,
        })
        pending.clear()

    if not markdown:
        # Standalone code and configuration files are opaque. A semantic cut could change their meaning.
        if lines and any(line.strip() for line in lines):
            pending.append((0, len(lines), "code"))
        flush()
    else:
        for start, end, kind, heading in blocks(lines):
            cost = estimate("".join(lines[start:end]))
            if heading:
                flush()
                level, title, _ = heading
                hierarchy[:] = [(depth, parent) for depth, parent in hierarchy if depth < level]
                hierarchy.append((level, title if len(title) <= 200 else title[:199] + "…"))
                if pypdf and (page := PAGE.fullmatch(title)):
                    current_page = int(page[1])
                running_tokens = 0
            elif pending and running_tokens + cost > target and any(unit[2] != "heading" for unit in pending):
                flush()
                running_tokens = 0
            pending.append((start, end, kind))
            running_tokens += cost
        flush()

    seen = Counter()
    for chunk in chunks:
        base = chunk["id"]
        seen[base] += 1
        if seen[base] > 1:
            chunk["id"] += "-" + str(seen[base])
    return chunks
