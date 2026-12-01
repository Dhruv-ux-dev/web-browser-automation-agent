"""Turn HTML into what a language model needs: readable text, data tables and links."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString

NOISE = ["script", "style", "noscript", "svg", "template", "iframe", "canvas", "button", "select", "input"]
PAGE_CHROME = ["nav", "footer", "aside"]
BLOCKS = [
    "p", "div", "section", "article", "main", "header", "li", "ul", "ol", "dl", "dt", "dd", "tr", "table",
    "pre", "blockquote", "figure", "figcaption", "form", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
]


def clean(text: str) -> str:
    return " ".join(text.split())


def parse(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def page_title(soup: BeautifulSoup) -> str:
    return clean(soup.title.get_text()) if soup.title else ""


def content_root(soup: BeautifulSoup):
    """The element that holds the page's content: <main>, else a single <article>, else the body.
    Listing pages often wrap every item in its own <article>, so several articles mean the whole body."""
    main = soup.find("main") or soup.find(attrs={"role": "main"})
    if main is not None:
        return main
    articles = soup.find_all("article")
    if len(articles) == 1:
        return articles[0]
    return soup.body or soup


RATING_CLASS = re.compile(r"rating|stars?\b", re.I)


def _describe_empty_elements(root) -> None:
    """Give text to elements that show information only visually: an aria-label, or a star rating drawn with CSS
    classes such as class="star-rating Three"."""
    for tag in root.find_all(True):
        if tag.get_text(strip=True):
            continue
        label = clean(tag.get("aria-label", ""))
        classes = tag.get("class") or []
        if label:
            tag.append(NavigableString(f" {label} "))
        elif any(RATING_CLASS.search(c) for c in classes):
            value = " ".join(c for c in classes if not RATING_CLASS.search(c))
            if value:
                tag.append(NavigableString(f" Rating: {value} "))


def _expand_truncated_links(root) -> None:
    """Listings often cut long link text ('A Light in the ...') and keep the full text in the title attribute."""
    for link in root.find_all("a", title=True):
        shown = clean(link.get_text(" "))
        full = clean(link["title"])
        stem = shown.rstrip(".… ").lower()
        if shown.endswith(("...", "…")) and stem and full.lower().startswith(stem):
            link.string = full


def readable_text(html: str, max_chars: int = 6000) -> tuple[str, str, bool]:
    """Return (title, text, truncated). Headings become '#' lines and list items '- ' lines."""
    soup = parse(html)
    title = page_title(soup)
    for tag in soup(NOISE):
        tag.decompose()
    root = content_root(soup)
    for tag in root.find_all(PAGE_CHROME):
        tag.decompose()
    _describe_empty_elements(root)
    _expand_truncated_links(root)
    articles = root.find_all("article")
    if len(articles) > 1:
        # Separate the items of a listing so each one's details (rating, price) stay with it.
        for article in articles:
            article.insert_before(NavigableString("\n---\n"))
    for level in range(1, 7):
        for heading in root.find_all(f"h{level}"):
            heading.insert(0, NavigableString("#" * level + " "))
    for item in root.find_all("li"):
        item.insert(0, NavigableString("- "))
    for cell in root.find_all(["td", "th"]):
        cell.append(NavigableString(" | "))
    for block in root.find_all(BLOCKS):
        block.insert_before(NavigableString("\n"))
        block.insert_after(NavigableString("\n"))

    lines: list[str] = []
    for raw in root.get_text("").splitlines():
        line = clean(raw).rstrip(" |")
        if line and line not in ("-", "#") and (not lines or lines[-1] != line):
            lines.append(line)

    text, truncated, used = [], False, 0
    for line in lines:
        if used + len(line) + 1 > max_chars:
            truncated = True
            break
        text.append(line)
        used += len(line) + 1
    return title, "\n".join(text), truncated


FOOTNOTE = re.compile(r"\[\s*(?:\d{1,3}|[a-z]|note \d+|nb \d+|citation needed)\s*\]", re.IGNORECASE)


def _cells(row) -> list:
    return row.find_all(["th", "td"], recursive=False)


def _span(cell, name: str) -> int:
    try:
        return max(1, min(int(cell.get(name, 1)), 20))
    except (TypeError, ValueError):
        return 1


def _fill_carried(row: list[str], col: int, carried: dict) -> int:
    """Append cells that span down into this row from earlier rows, starting at col. Returns the next column."""
    while col in carried:
        left, text = carried[col]
        row.append(text)
        if left <= 1:
            del carried[col]
        else:
            carried[col] = [left - 1, text]
        col += 1
    return col


def _grid(table) -> list[tuple[bool, list[str]]]:
    """Expand a table into rows of cell text, repeating cells across their colspan and rowspan.
    Each row comes with a flag that says whether it is a header row (all <th>, or inside <thead>)."""
    grid, carried = [], {}  # carried: column -> [rows left, text] for cells spanning down from earlier rows
    for tr in table.find_all("tr"):
        if tr.find_parent("table") is not table:
            continue
        row, col = [], 0
        cells = _cells(tr)
        for cell in cells:
            col = _fill_carried(row, col, carried)
            text = clean(FOOTNOTE.sub("", cell.get_text(" ")))
            rowspan = _span(cell, "rowspan")
            for _ in range(_span(cell, "colspan")):
                row.append(text)
                if rowspan > 1:
                    carried[col] = [rowspan - 1, text]
                col += 1
        _fill_carried(row, col, carried)
        if any(row):
            header = tr.find_parent("thead") is not None or (bool(cells) and all(c.name == "th" for c in cells))
            grid.append((header, row))
    return grid


def tables(html: str, max_tables: int = 3, max_rows: int = 50) -> list[dict]:
    """Extract data tables as {caption, columns, rows, total_rows}. Layout tables (one column or row) are skipped.
    Multi-row headers are merged into one name per column, for example 'City proper / Population'."""
    soup = parse(html)
    found = []
    for table in soup.find_all("table"):
        if table.find_parent("table") is not None:
            continue
        grid = _grid(table)
        width = max((len(row) for _, row in grid), default=0)
        if len(grid) < 2 or width < 2:
            continue
        header_rows = []
        while grid and grid[0][0] and len(header_rows) < 3 and len(grid) > 1:
            header_rows.append(grid.pop(0)[1])
        columns = []
        for i in range(width):
            parts = []
            for row in header_rows:
                if i < len(row) and row[i] and row[i] not in parts:
                    parts.append(row[i])
            columns.append(" / ".join(parts) or f"Column {i + 1}")
        body = [(row + [""] * width)[:width] for _, row in grid]
        caption = clean(FOOTNOTE.sub("", table.caption.get_text(" "))) if table.caption else ""
        found.append({"caption": caption, "columns": columns, "rows": body[:max_rows], "total_rows": len(body)})
        if len(found) >= max_tables:
            break
    return found


def links(html: str, base_url: str, contains: str = "", limit: int = 30) -> list[dict]:
    """Return unique http(s) links as {text, url}, optionally only those whose text or URL contains `contains`."""
    soup = parse(html)
    needle = contains.lower().strip()
    by_url: dict[str, dict] = {}
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            continue
        url = urljoin(base_url, href)
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        image = anchor.find("img")
        text = (
            clean(anchor.get_text(" ")) or clean(anchor.get("title", "")) or clean(anchor.get("aria-label", ""))
            or (clean(image.get("alt", "")) if image else "")
        )
        if url in by_url:
            # The same link often appears twice (image, then title); keep the most descriptive text.
            if len(text) > len(by_url[url]["text"]):
                by_url[url]["text"] = text[:120]
            continue
        by_url[url] = {"text": text[:120], "url": url}
    found = [
        link for link in by_url.values()
        if not needle or needle in link["text"].lower() or needle in link["url"].lower()
    ]
    return found[:limit]
