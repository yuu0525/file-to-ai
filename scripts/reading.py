"""Budgeted Markdown reading for indexed workspaces. No model calls or uploads."""

from hashlib import sha256
from pathlib import Path

from context_index import md_text, read_body_path
from context_text import DATA_EXTENSIONS, estimate
from retrieval import focus_offset, rank_chunks, verified_spans

DEFAULT_BUDGET = 16_000


def unique_texts(entries):
    seen = set()
    for entry in entries:
        if not entry.get("chunks"):
            continue
        identity = (entry["sha256"], entry.get("body_sha256"))
        if identity not in seen:
            seen.add(identity)
            yield entry


def file_title(entry):
    return f'## {md_text(entry["display_path"])} · 全文\n\n'


def file_cost(entry):
    return estimate(file_title(entry)) + entry["tokens"] + 2


def reading_plan(entries, budget=DEFAULT_BUDGET, mode="auto"):
    texts = list(unique_texts(entries))
    total = sum(map(file_cost, texts))
    if mode == "auto":
        if not texts or total > 4 * budget:
            mode = "index"
        else:
            mode = "full" if total <= budget else "hybrid"
    if mode == "full" and total > budget:
        raise ValueError(f"full text needs about {total} tokens; raise --budget or use --mode auto")
    if mode == "full" and not texts:
        raise ValueError("no indexed text available; check INDEX.md")
    missing = sum(not entry.get("chunks") for entry in entries)
    return {
        "mode": mode, "budget": budget, "full_tokens": total, "text_files": len(texts),
        "duplicates": len(entries) - len(texts) - missing, "without_text": missing,
        "data_files": sum(entry.get("backend") == "workbook" or
                          Path(entry["source"]).suffix.lower() in DATA_EXTENSIONS for entry in entries),
        "warnings": sum(bool(entry.get("warnings")) for entry in entries),
    }


def whole_file(root, entry):
    body = read_body_path(root, entry)
    raw = body.read_bytes()
    if sha256(raw).hexdigest() != entry.get("body_sha256", entry["sha256"]):
        raise ValueError("source changed; rerun Workspace")
    return file_title(entry) + raw.decode("utf-8-sig") + "\n\n"


def outline(entries, budget):
    lines = []
    for entry in entries:
        if budget < 3:
            break
        label = md_text(entry["display_path"])
        description = md_text(entry.get("overview") or entry["status"])
        short = f"- {label}\n"
        row = f"- {label} · {description[:80]}\n"
        if estimate(row) > budget:
            row = short
        if estimate(row) <= budget:
            lines.append(row)
            budget -= estimate(row)
    return "".join(lines), len(entries) - len(lines)


def local_section(chunks, index, budget):
    """Expand to the containing heading and contiguous subheadings if they fit."""
    hit = chunks[index]
    heading = hit["section"]
    start, end = index, index + 1
    remaining = budget - hit["tokens"]
    while start and chunks[start - 1]["section"] == heading and remaining >= 0:
        start -= 1
        remaining -= chunks[start]["tokens"]
    while end < len(chunks) and remaining >= 0:
        following = chunks[end]["section"]
        if (not heading and following) or following[:len(heading)] != heading:
            break
        remaining -= chunks[end]["tokens"]
        end += 1
    return chunks[start:end] if remaining >= 0 else [hit]


def citation(entry, group, label):
    first, last = group[0], group[-1]
    title = md_text(" / ".join(first["section"]) or "正文")
    pages = sorted({page for chunk in group for page in chunk["source_pages"]})
    page_note = " · 原始页 " + ", ".join(map(str, pages)) if pages else ""
    return (f'## {md_text(entry["display_path"])} · {title} · {label}\n'
            f'L3 行 {first["lines"][0]}–{last["lines"][1]}{page_note} · {first["id"]}\n\n')


def excerpt(text, query, budget):
    """Fit a contiguous window around the best cue, even late in a long line."""
    position = focus_offset(text, query)
    if position is None or budget < 16:
        return ""
    low, high = 1, min(len(text), 4 * budget)
    best = ""
    while low <= high:
        width = (low + high) // 2
        start = min(len(text) - width, max(0, position - width // 3))
        candidate = text[start:start + width]
        if estimate(candidate) <= budget:
            best = candidate
            low = width + 1
        else:
            high = width - 1
    return best


def select_passage(root, entry, chunks, index, budget, seen, mode, query):
    hit = chunks[index]
    if (mode == "hybrid" and file_cost(entry) <= budget
            and not any(chunk["content_sha256"] in seen for chunk in chunks)):
        return whole_file(root, entry), chunks, False
    section = local_section(chunks, index, budget)
    if len(section) > 1 and not any(chunk["content_sha256"] in seen for chunk in section):
        title = citation(entry, section, "章节")
        if estimate(title) + sum(item["tokens"] + 2 for item in section) <= budget:
            content = "".join(text + "\n\n" for _, text in verified_spans(root, entry, section))
            return title + content, section, False
    title = citation(entry, [hit], "分块")
    if estimate(title) + hit["tokens"] + 2 <= budget:
        (_, body), = verified_spans(root, entry, [hit])
        return title + body + "\n\n", [hit], False
    title = citation(entry, [hit], "分块内节选")
    available = budget - estimate(title) - 2
    if available >= 16:
        (_, body), = verified_spans(root, entry, [hit])
        partial = excerpt(body, query, available)
        if partial:
            return title + partial + "\n\n", [hit], True
    return "", [], False


def selected_text(root, documents, matches, query, plan, limit, directory):
    remaining = plan["budget"] - estimate(directory)
    positions = {chunk["id"]: (doc["chunks"], i) for _, doc in documents
                 for i, chunk in enumerate(doc["chunks"])}
    files = {entry["sha256"] for entry, _, _ in matches}
    seen, parts = set(), []
    excerpts = 0
    for entry, chunk, _ in matches:
        if len(parts) == limit or remaining < 1:
            break
        if chunk["content_sha256"] in seen:
            continue
        chunks, index = positions[chunk["id"]]
        # Keep room for a second source if two citations can reasonably fit.
        share = remaining
        if not parts and limit > 1 and len(files) > 1 and remaining >= 320:
            share = remaining // 2
        fragment, selected, partial = select_passage(
            root, entry, chunks, index, share, seen, plan["mode"], query)
        if not fragment and share < remaining:
            fragment, selected, partial = select_passage(
                root, entry, chunks, index, remaining, seen, plan["mode"], query)
        if fragment:
            parts.append(fragment)
            remaining -= estimate(fragment)
            seen.update(item["content_sha256"] for item in selected)
            excerpts += partial
    plan.update(matches=len(matches), groups=len(parts), excerpts=excerpts)
    return directory + "".join(parts), "selected" if parts else "budget_too_small"


def read_context(root, manifest, documents, options):
    entries = manifest["entries"]
    plan = reading_plan(entries, options.budget, options.mode)
    mode = plan["mode"]
    query = options.query.strip()
    if mode == "full":
        text = "".join(whole_file(root, entry) for entry in unique_texts(entries))
        status = "all_indexed_text"
    elif not query:
        text, plan["outline_omitted"] = outline(entries, min(options.budget, 1600))
        status = "need_query"
    else:
        matches = rank_chunks(documents, query, root)
        if matches:
            allowance = min(options.budget // 5, 1600) if mode == "hybrid" else 0
            directory, plan["outline_omitted"] = outline(entries, allowance)
            text, status = selected_text(root, documents, matches, query, plan, options.limit, directory)
        else:
            text, status = "", "no_match"
    cost = estimate(text)
    if cost > options.budget:
        raise ValueError("reading exceeded the estimated token budget")
    return {**plan, "status": status, "estimated_tokens": cost, "markdown": text}
