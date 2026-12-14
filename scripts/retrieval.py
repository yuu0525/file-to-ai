"""Deterministic lexical search over indexed text, using one source handle at a time."""

from hashlib import sha256
import re

from context_index import read_body_path
from context_text import words

# A small set of equivalent search cues, not a semantic model. Score each group
# once even when its terms repeat in the filename, heading and body.
ALIASES = (
    ("补交", "迟交", "逾期提交", "延期提交", "late submission", "late submissions"),
    ("截止", "截至", "最晚", "最迟", "期限", "到期", "deadline", "deadlines", "due date", "due by"),
    ("验收标准", "验收条件", "验收要求", "acceptance criteria", "acceptance requirements"),
    ("安全裕度", "安全余量", "安全边际", "safety margin", "margin of safety"),
    ("样本量", "样本数", "样本大小", "sample size"),
    ("研究方法", "研究设计", "methodology", "research methods", "study design"),
    ("局限性", "局限之处", "研究不足", "limitations"),
    ("预算", "经费预算", "budget"),
)
TOKEN = re.compile(r"[a-z0-9]+(?:[_.:/-][a-z0-9]+)*%?|[\u3400-\u9fff]+", re.I | re.ASCII)
NOISE = set("what which when where how does did do can please 是什 什么 么时 时候 多少 如何 请问 哪些 哪个".split())


TIME_QUESTION = re.compile(r"最晚|最迟|何时|几点|什么时候|截止|期限|\b(?:when|deadline|due date|what time)\b", re.I | re.ASCII)
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DATE_OR_TIME = re.compile(
    r"\d{1,2}(?:[月:：/]\d{1,2}|[点时日号])|\d{4}-\d{1,2}-\d{1,2}"
    rf"|\d{{1,2}}\s+{MONTH}\b|\b{MONTH}\s+\d{{1,2}}", re.I | re.ASCII,
)


def _literal(term):
    # ASCII boundaries must allow adjacent Chinese text. Neither a longer ID
    # nor the fractional part of a different number is an exact match.
    pattern = re.escape(term)
    if term[0].isascii() and term[0].isalnum():
        pattern = r"(?<![a-z0-9])" + pattern
    if term[-1].isascii() and term[-1].isalnum():
        pattern += r"(?![a-z0-9])"
    if term[0].isdigit():
        pattern = r"(?<!\d\.)" + pattern
    if term[-1].isdigit():
        pattern += r"(?!\.\d)"
    return re.compile(pattern, re.I | re.ASCII)


def _signals(query):
    query = query.strip().strip('“”"？?').strip()
    signals, selectors = {}, set()
    for token in TOKEN.findall(query):
        if any(char.isdigit() for char in token):
            pattern = _literal(token)
            signals[pattern] = 24
            # An ID, decimal or time must occur literally. Bare integers can
            # also be instructions such as "list 3 examples".
            if not token.isdigit() or "编号" in query:
                selectors.add(pattern)
        else:
            for word in set(words(token)) - NOISE:
                signals[_literal(word)] = 2 if word.isascii() else 1
    for group in ALIASES:
        if any(_literal(term).search(query) for term in group):
            # Do not count "deadline" twice and outrank another passage that
            # matches both the subject and "due by".
            for term in group:
                signals.pop(_literal(term), None)
            pattern = "|".join(_literal(term).pattern for term in group)
            signals[re.compile(pattern, re.I | re.ASCII)] = 6
    if signals and query:
        phrase = _literal(query)
        signals[phrase] = max(signals.get(phrase, 0), 12)
    return signals, selectors


def focus_offset(text, query):
    """Choose a character offset for a budgeted excerpt; never use casefolded offsets."""
    signals, _ = _signals(query)
    hits = [(weight, match.start()) for pattern, weight in signals.items()
            if (match := pattern.search(text))]
    if not hits:
        return None
    if TIME_QUESTION.search(query) and (date := DATE_OR_TIME.search(text)):
        signals[DATE_OR_TIME] = 5
        hits.append((5, date.start()))

    # Anchor at an identifier or exact phrase first. Otherwise prefer several
    # nearby cues over an isolated heading near the start of a long chunk.
    def priority(hit):
        weight, offset = hit
        nearby = sum(w for pattern, w in signals.items()
                     if pattern.search(text, max(0, offset - 120), offset + 120))
        return weight if weight >= 12 else 0, nearby, weight, -offset

    return max(hits, key=priority)[1]


def verified_spans(root, entry, chunks):
    """Read each indexed source span only after verifying its recorded hash."""
    if not chunks:
        return
    path = read_body_path(root, entry)
    size = path.stat().st_size
    with path.open("rb") as stream:
        for chunk in chunks:
            start, end = chunk["bytes"]
            if not 0 <= start < end <= size:
                raise ValueError("invalid source span; rerun Workspace")
            stream.seek(start)
            raw = stream.read(end - start)
            if sha256(raw).hexdigest() != chunk["span_sha256"]:
                raise ValueError("source span changed; rerun Workspace")
            yield chunk, raw.decode("utf-8-sig" if start == 0 else "utf-8")


def rank_chunks(documents, query, root=None, *, unavailable=None):
    """Search headings, paths and verified full text. Without root use L2 terms only."""
    signals, selectors = _signals(query)
    temporal = TIME_QUESTION.search(query)
    if not signals:
        return []

    def hits(text):
        return {pattern for pattern in signals if pattern.search(text)}

    def document_hits(entry, document):
        matches = []
        path = hits(entry["display_path"])
        chunks = document["chunks"]
        spans = (verified_spans(root, entry, chunks) if root is not None else
                 ((chunk, " ".join(chunk["terms"])) for chunk in chunks))
        for chunk, text in spans:
            section = chunk["section"]
            title = hits(section[-1]) if section else set()
            body = hits(text)
            found = body | title | path
            if not found or (selectors and found.isdisjoint(selectors)):
                continue
            score = sum(signals[term] for term in found)
            if len(section) > 1:
                score += min(2, len(hits(" / ".join(section[:-1])) - found))
            if temporal and body and DATE_OR_TIME.search(text):
                score += 5
            # Favor direct evidence over path-only hints without letting a noisy
            # heading drown out a passage containing several different cues.
            score += bool(title) + min(2, len(body))
            matches.append((entry, chunk, score))
        return matches

    matches = []
    for entry, document in documents:
        try:
            matches.extend(document_hits(entry, document))
        except (OSError, ValueError):
            # Export can identify every excluded file. Interactive searches
            # must fail visibly instead of returning silently incomplete hits.
            if unavailable is None:
                raise
            unavailable.add(entry["file_id"])
    return sorted(matches, key=lambda row: (-row[2], row[0]["display_path"], row[1]["lines"][0]))
