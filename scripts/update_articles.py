#!/usr/bin/env python3
"""Update README's latest-articles section from the author's RSS feeds."""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import html
import os
import re
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

START_MARKER = "<!-- LATEST_ARTICLES:START -->"
END_MARKER = "<!-- LATEST_ARTICLES:END -->"
MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_ARTICLES = 5
TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class Feed:
    source: str
    url: str
    hostname: str
    article_path: str
    slug_pattern: str


@dataclass(frozen=True)
class Article:
    title: str
    url: str
    published: dt.datetime
    source: str


FEEDS = (
    Feed("DEV", "https://dev.to/feed/enjoydarts", "dev.to", "/enjoydarts/", r"[A-Za-z0-9_-]+"),
    Feed("Zenn", "https://zenn.dev/enjoydarts/feed", "zenn.dev", "/enjoydarts/articles/", r"[A-Za-z0-9_-]+"),
    Feed("Blog", "https://enjoydarts.blog/feed", "enjoydarts.blog", "/archives/", r"[0-9]+"),
)


def valid_article_url(url: str, feed: Feed) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == feed.hostname
            and parsed.username is None
            and parsed.password is None
            and parsed.port is None
            and parsed.path.startswith(feed.article_path)
            and re.fullmatch(feed.article_path + feed.slug_pattern, parsed.path)
            and not parsed.query
            and not parsed.fragment
            and not re.search(r"[\s\x00-\x1f\x7f()\[\]]", url)
        )
    except ValueError:
        return False


def fetch_feed(feed: Feed) -> list[Article]:
    request = urllib.request.Request(
        feed.url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; enjoydarts-profile-readme/1.0)"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        final_url = urlsplit(response.geturl())
        expected_host = urlsplit(feed.url).hostname
        if (
            final_url.scheme != "https"
            or final_url.hostname != expected_host
            or final_url.username is not None
            or final_url.password is not None
            or final_url.port not in (None, 443)
        ):
            raise ValueError(f"{feed.source} feed redirected to an unexpected host")
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError(f"{feed.source} feed exceeds the {MAX_FEED_BYTES}-byte limit")

    try:
        xml_text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"{feed.source} feed is not valid UTF-8") from error
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml_text, re.IGNORECASE):
        raise ValueError(f"{feed.source} feed contains a forbidden XML declaration")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        raise ValueError(f"{feed.source} feed contains malformed XML") from error
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError(f"{feed.source} feed is not a supported RSS document")

    articles = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        published_text = (item.findtext("pubDate") or "").strip()
        if not title or len(title) > 300 or any(ord(char) < 32 for char in title):
            continue
        if not valid_article_url(url, feed):
            continue
        try:
            published = email.utils.parsedate_to_datetime(published_text)
            if published is None or published.tzinfo is None:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        articles.append(Article(title, url, published.astimezone(dt.timezone.utc), feed.source))
    if not articles:
        raise ValueError(f"{feed.source} feed contains no valid article entries")
    return articles


def select_articles(
    articles: list[Article], excluded_urls: set[str] | None = None
) -> list[Article]:
    excluded_urls = excluded_urls or set()
    selected = []
    seen_urls = set(excluded_urls)
    seen_titles = set()
    for article in sorted(articles, key=lambda item: (item.published, item.url), reverse=True):
        normalized_title = " ".join(article.title.casefold().split())
        if article.url in seen_urls or normalized_title in seen_titles:
            continue
        seen_urls.add(article.url)
        seen_titles.add(normalized_title)
        selected.append(article)
        if len(selected) == MAX_ARTICLES:
            break
    return selected


def format_articles(articles: list[Article]) -> str:
    lines = []
    for article in articles:
        title = html.escape(article.title, quote=False)
        title = re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", title)
        lines.append(
            f"- [{title}]({article.url}) · {article.source} · {article.published.date().isoformat()}"
        )
    return "\n".join(lines)


def replace_article_region(document: str, replacement: str) -> str:
    lines = document.splitlines(keepends=True)
    start_lines = [index for index, line in enumerate(lines) if line.rstrip("\r\n") == START_MARKER]
    end_lines = [index for index, line in enumerate(lines) if line.rstrip("\r\n") == END_MARKER]
    if (
        document.count(START_MARKER) != 1
        or document.count(END_MARKER) != 1
        or len(start_lines) != 1
        or len(end_lines) != 1
        or start_lines[0] >= end_lines[0]
    ):
        raise ValueError("README must contain exactly one ordered pair of article markers")
    return "".join(lines[: start_lines[0] + 1]) + replacement + "\n" + "".join(lines[end_lines[0] :])


def representative_urls(document: str) -> set[str]:
    static_document = replace_article_region(document, "")
    pattern = r"https://(?:dev\.to/enjoydarts|zenn\.dev/enjoydarts/articles|enjoydarts\.blog/archives)/[^\s)\]>]+"
    return set(re.findall(pattern, static_document))


def write_if_changed(path: Path, content: str) -> bool:
    if path.read_bytes() == content.encode("utf-8"):
        return False
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, path.stat().st_mode)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise
    return True


def update_readme(path: Path, fetcher=fetch_feed) -> bool:
    all_articles = []
    for feed in FEEDS:
        all_articles.extend(fetcher(feed))
    document = path.read_bytes().decode("utf-8")
    selected = select_articles(all_articles, representative_urls(document))
    updated = replace_article_region(document, format_articles(selected))
    return write_if_changed(path, updated)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--readme", type=Path, default=Path("README.md"))
    arguments = parser.parse_args()
    try:
        changed = update_readme(arguments.readme)
    except Exception as error:
        print(f"Article update failed. README was left unchanged: {error}", file=sys.stderr)
        return 1
    print("README updated." if changed else "README already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
