"""
Velpen MCP - Web Extractor
- Prefers Trafilatura (if installed) for high-quality article extraction.
- Gracefully falls back to BeautifulSoup-based cleaner when Trafilatura isn't available.
-Produces user-ready plain text: headings, bullets, paragraph spacing, and minimal noise.
"""

from typing import List, Iterable, Set, Optional
import re

# -------- Optional: Trafilatura (best for articles/blogs) --------
TRAFILATURA_AVAILABLE = False
try:
    import trafilatura  # type: ignore
    TRAFILATURA_AVAILABLE = True
except Exception:
    TRAFILATURA_AVAILABLE = False

# -------- Fallback stack: requests + BeautifulSoup --------
import requests
from bs4 import BeautifulSoup, Comment

# -------- Constants --------
USER_AGENT = "VelpenBot/1.0 (+https://velpen.example)"
DEFAULT_TIMEOUT = 10
MAX_CHARS_HARD_LIMIT = 200_000  # sanity guard
READABLE_TAGS = {"h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre"}

# -------- Public API (keep signature used by main.py) --------
def extract_relevant_text(url: str, prompt: str = "", max_chars: int = 20000) -> str:
    """
    Extract clean, readable text from a URL.
    - If Trafilatura is present, try it first (best for news/articles).
    - Otherwise (or if it fails), use our BeautifulSoup-based cleaner.
    - Post-process to normalize whitespace, add friendly breaks, remove refs like [ 12 ].
    - Truncate elegantly to max_chars.
    """
    max_chars = _safe_max_chars(max_chars)

    # 1) Try Trafilatura for best readability on article-like pages
    if TRAFILATURA_AVAILABLE:
        try:
            text = _extract_with_trafilatura(url)
            if text:
                return _finalize_text(text, max_chars)
        except Exception as e:
            print(f"Trafilatura failed for {url}: {e}")

    # 2) Fallback: requests + BeautifulSoup cleaner
    try:
        resp = requests.get(url, timeout=DEFAULT_TIMEOUT, headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            print(f"Failed to fetch {url}: {resp.status_code}")
            return ""
        text = _extract_with_bs4(resp.content)
        return _finalize_text(text, max_chars)
    except Exception as e:
        print(f"BeautifulSoup fallback failed for {url}: {e}")
        return ""


# =========================
# Trafilatura path
# =========================
def _extract_with_trafilatura(url: str) -> str:
    """
    Use Trafilatura to fetch and extract main content as plain text.
    Returns empty string if extraction isn't suitable.
    """
    downloaded = trafilatura.fetch_url(url)  # type: ignore
    if not downloaded:
        return ""

    # include_links=False -> cleaner text
    # include_comments=False -> no HTML comments or boilerplate
    # favor_recall=True     -> slightly longer extracts (good for completeness)
    text = trafilatura.extract(  # type: ignore
        downloaded,
        include_links=False,
        include_comments=False,
        favor_recall=True,
        output="txt",
    )
    return text or ""


# =========================
# BeautifulSoup path
# =========================
def _extract_with_bs4(html_bytes: bytes) -> str:
    """
    Clean extraction from raw HTML using BeautifulSoup:
    - Remove noisy tags (script/style/nav/footer/header/iframes/forms/aside)
    - Drop HTML comments
    - Walk readable tags preserving order
    - Rebuild lists with '- ' bullets
    - Keep headings and paragraphs as blocks
    """
    soup = BeautifulSoup(html_bytes, "lxml")
    _remove_noise(soup)

    body = soup.body or soup
    elements = list(_iter_readable_elements(body))

    # Build readable lines preserving visual order
    raw_lines: List[str] = []
    for el in elements:
        raw_lines.extend(_format_line_for_element(el))

    if not raw_lines:
        # Fallback: all visible text from body
        fallback = body.get_text(separator=" ", strip=True)
        return " ".join(fallback.split())

    return _post_normalize(raw_lines)


def _remove_noise(soup: BeautifulSoup) -> None:
    """Strip tags that frequently add noise and remove HTML comments."""
    for tag in soup(["script", "style", "noscript", "iframe", "footer", "header", "nav", "form", "aside"]):
        tag.decompose()
    for c in soup.find_all(string=lambda t: isinstance(t, Comment)):
        c.extract()


def _iter_readable_elements(body: BeautifulSoup) -> Iterable:
    """Yield readable elements in visual order within <body>."""
    for el in body.find_all(list(READABLE_TAGS), recursive=True):
        yield el


def _format_line_for_element(el) -> List[str]:
    """
    Convert a readable element to one or more text lines:
    - h1/h2/h3: standalone blocks (blank line after)
    - li: '- ' bullet
    - p, blockquote, pre: paragraph blocks
    - ul/ol: no direct text (their <li> children handle content)
    """
    name = (el.name or "").lower()
    txt = el.get_text(" ", strip=True)
    if not txt:
        return []

    if name in {"h1", "h2", "h3"}:
        return [txt, ""]

    if name in {"p", "blockquote", "pre"}:
        return [txt, ""]

    if name == "li":
        return [f"- {txt}"]

    if name in {"ul", "ol"}:
        return []

    return [txt]


def _post_normalize(lines: List[str]) -> str:
    """
    Normalize whitespace and spacing:
    - collapse multiple spaces
    - avoid repeated blank lines
    - insert double newlines after sentence endings ('. ') to improve readability
    - keep bullets as separate lines
    """
    cleaned: List[str] = []
    last_blank = False
    for line in lines:
        # Keep bullets intact but normalize spaces within the line
        if line.startswith("- "):
            s = "- " + " ".join(line[2:].split())
        else:
            s = " ".join(line.split())

        if not s:
            if not last_blank:
                cleaned.append("")
            last_blank = True
        else:
            cleaned.append(s)
            last_blank = False

    text = "\n".join(cleaned).strip()

    # Add breathing room after sentence endings ('. ')
    text = text.replace(". ", ".\n\n")

    # Final pass to avoid multiple blank lines
    final_lines = []
    last_blank = False
    for l in text.splitlines():
        if l.strip() == "":
            if not last_blank:
                final_lines.append("")
            last_blank = True
        else:
            final_lines.append(l.rstrip())
            last_blank = False

    return "\n".join(final_lines).strip()


# =========================
# Shared post-processing
# =========================
def _finalize_text(text: str, max_chars: int) -> str:
    """
    Final polishing for user-facing readability:
    - remove Wikipedia-like numeric refs: [ 12 ]
    - strip zero-width spaces
    - collapse excessive whitespace
    - friendly truncation at max_chars
    """
    # Remove bracketed numeric references like: [ 12 ]  or [12]
    text = re.sub(r"\[\s*\d+\s*\]", "", text)

    # Remove zero-width spaces and other invisibles often seen on Wikipedia/News
    text = text.replace("\u200b", "").replace("\ufeff", "")

    # Collapse excessive whitespace around bullets and headings
    text = _collapse_runs(text)

    # Truncate elegantly
    if len(text) > max_chars:
        cut = text[:max_chars]
        if " " in cut:
            cut = cut[:cut.rfind(" ")] + "..."
        text = cut

    return text.strip()


def _collapse_runs(s: str) -> str:
    """
    Collapse 3+ blank lines to max 2, and normalize trailing spaces.
    """
    # Normalize Windows/Mac line endings
    s = s.replace("\r\n", "\n").replace("\r", "\n")

    # Trim trailing spaces on each line
    s = "\n".join(line.rstrip() for line in s.split("\n"))

    # Collapse 3+ blank lines → 2
    s = re.sub(r"\n{3,}", "\n\n", s)

    return s


def _safe_max_chars(n: int) -> int:
    """Clamp max_chars to a sane range."""
    try:
        n = int(n)
    except Exception:
        return 20000
    if n <= 0:
        return 20000
    if n > MAX_CHARS_HARD_LIMIT:
        return MAX_CHARS_HARD_LIMIT
    return n


# (Optional) Prompt keywords — reserved for future soft-guidance if needed
def get_keywords(prompt: str) -> Set[str]:
    """Lowercase keywords (>4 chars). Not used to reorder, kept for future tuning."""
    return {w.lower() for w in (prompt or "").split() if len(w) > 4}
