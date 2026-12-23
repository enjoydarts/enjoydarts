import datetime as dt
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))

from update_articles import (
    FEEDS,
    Article,
    fetch_feed,
    format_articles,
    replace_article_region,
    select_articles,
    update_readme,
    valid_article_url,
)

UTC = dt.timezone.utc


class ArticleUpdateTests(unittest.TestCase):
    def test_selects_newest_five_after_deduplicating_urls_and_titles(self):
        articles = [
            Article("A", "https://dev.to/enjoydarts/a", dt.datetime(2026, 12, 1, tzinfo=UTC), "DEV"),
            Article("B", "https://zenn.dev/enjoydarts/articles/b", dt.datetime(2026, 12, 2, tzinfo=UTC), "Zenn"),
            Article("C", "https://enjoydarts.blog/archives/3", dt.datetime(2026, 12, 3, tzinfo=UTC), "Blog"),
            Article("D", "https://dev.to/enjoydarts/d", dt.datetime(2026, 12, 4, tzinfo=UTC), "DEV"),
            Article("E", "https://zenn.dev/enjoydarts/articles/e", dt.datetime(2026, 12, 5, tzinfo=UTC), "Zenn"),
            Article("F", "https://dev.to/enjoydarts/f", dt.datetime(2026, 12, 6, tzinfo=UTC), "DEV"),
            Article("duplicate URL", "https://dev.to/enjoydarts/f", dt.datetime(2026, 12, 7, tzinfo=UTC), "DEV"),
            Article("A", "https://dev.to/enjoydarts/a-copy", dt.datetime(2026, 12, 8, tzinfo=UTC), "DEV"),
        ]
        selected = select_articles(articles)
        self.assertEqual([article.title for article in selected], ["A", "duplicate URL", "E", "D", "C"])

    def test_excludes_representative_article_urls(self):
        articles = [
            Article("Featured", "https://dev.to/enjoydarts/featured", dt.datetime(2026, 12, 8, tzinfo=UTC), "DEV"),
            Article("Recent", "https://dev.to/enjoydarts/recent", dt.datetime(2026, 12, 7, tzinfo=UTC), "DEV"),
        ]
        selected = select_articles(articles, {"https://dev.to/enjoydarts/featured"})
        self.assertEqual([article.title for article in selected], ["Recent"])

    def test_formats_escaped_markdown_with_date_and_source(self):
        article = Article("A [title] <script>", "https://dev.to/enjoydarts/safe", dt.datetime(2026, 12, 23, tzinfo=UTC), "DEV")
        self.assertEqual(
            format_articles([article]),
            "- [A \\[title\\] &lt;script&gt;](https://dev.to/enjoydarts/safe) · DEV · 2026-12-23",
        )

    def test_replaces_only_a_well_formed_marker_region(self):
        document = "before\n<!-- LATEST_ARTICLES:START -->\nold\n<!-- LATEST_ARTICLES:END -->\nafter"
        self.assertEqual(
            replace_article_region(document, "new"),
            "before\n<!-- LATEST_ARTICLES:START -->\nnew\n<!-- LATEST_ARTICLES:END -->\nafter",
        )

    def test_rejects_missing_duplicate_reversed_or_non_line_markers(self):
        malformed = [
            "no markers",
            "<!-- LATEST_ARTICLES:START -->\n<!-- LATEST_ARTICLES:START -->\n<!-- LATEST_ARTICLES:END -->",
            "<!-- LATEST_ARTICLES:END -->\n<!-- LATEST_ARTICLES:START -->",
            "prefix <!-- LATEST_ARTICLES:START -->\n<!-- LATEST_ARTICLES:END -->",
        ]
        for document in malformed:
            with self.subTest(document=document), self.assertRaises(ValueError):
                replace_article_region(document, "new")

    def test_rejects_urls_outside_exact_feed_article_paths(self):
        feed = FEEDS[0]
        invalid_urls = [
            "http://dev.to/enjoydarts/post",
            "https://dev.to.evil.example/enjoydarts/post",
            "https://dev.to/enjoydarts/a) [x](https://evil.example)",
            "https://dev.to/enjoydarts/post?x=1",
            "https://dev.to/enjoydarts/post#fragment",
            "https://dev.to/enjoydarts/has whitespace",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                self.assertFalse(valid_article_url(url, feed))

    def test_rejects_feed_with_no_valid_article_entries(self):
        xml = b"<rss><channel><item><title>Bad</title><link>https://evil.test/p</link><pubDate>Wed, 23 Dec 2026 00:00:00 GMT</pubDate></item></channel></rss>"
        with mock.patch("update_articles.urllib.request.urlopen") as urlopen:
            response = urlopen.return_value.__enter__.return_value
            response.geturl.return_value = FEEDS[0].url
            response.read.return_value = xml
            with self.assertRaises(ValueError):
                fetch_feed(FEEDS[0])

    def test_rejects_xml_entity_declarations(self):
        xml = b'<!DOCTYPE rss [<!ENTITY x "bad">]><rss><channel><item><title>&x;</title></item></channel></rss>'
        with mock.patch("update_articles.urllib.request.urlopen") as urlopen:
            response = urlopen.return_value.__enter__.return_value
            response.geturl.return_value = FEEDS[0].url
            response.read.return_value = xml
            with self.assertRaises(ValueError):
                fetch_feed(FEEDS[0])

    def test_rejects_malformed_and_oversized_feeds(self):
        malformed_xml = b"<rss><channel>"
        oversized = b"x" * (2 * 1024 * 1024 + 1)
        for payload in (malformed_xml, oversized):
            with self.subTest(size=len(payload)), mock.patch("update_articles.urllib.request.urlopen") as urlopen:
                response = urlopen.return_value.__enter__.return_value
                response.geturl.return_value = FEEDS[0].url
                response.read.return_value = payload
                with self.assertRaises(ValueError):
                    fetch_feed(FEEDS[0])

    def test_rejects_feed_redirect_to_an_unexpected_host(self):
        for url in (
            "https://evil.example/feed",
            "http://dev.to/feed/enjoydarts",
            "https://dev.to:8443/feed/enjoydarts",
            "https://user@dev.to/feed/enjoydarts",
        ):
            with self.subTest(url=url), mock.patch("update_articles.urllib.request.urlopen") as urlopen:
                response = urlopen.return_value.__enter__.return_value
                response.geturl.return_value = url
                with self.assertRaises(ValueError):
                    fetch_feed(FEEDS[0])

    def test_successful_update_preserves_everything_outside_markers(self):
        original = b"before\r\n<!-- LATEST_ARTICLES:START -->\r\nold\r\n<!-- LATEST_ARTICLES:END -->\r\nafter\r\n"
        article = Article("Recent", "https://dev.to/enjoydarts/recent", dt.datetime(2026, 12, 23, tzinfo=UTC), "DEV")
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "README.md"
            path.write_bytes(original)
            articles = {feed.url: [article] for feed in FEEDS}
            self.assertTrue(update_readme(path, lambda feed: articles[feed.url]))
            expected = original.replace(b"old\r\n", (format_articles([article]) + "\n").encode())
            self.assertEqual(path.read_bytes(), expected)

    def test_feed_failure_keeps_existing_readme_unchanged(self):
        original = "before\n<!-- LATEST_ARTICLES:START -->\nold\n<!-- LATEST_ARTICLES:END -->\nafter"
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "README.md"
            path.write_text(original)
            calls = 0

            def failing_fetcher(feed):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("feed unavailable")
                return []

            with self.assertRaises(OSError):
                update_readme(path, failing_fetcher)
            self.assertEqual(path.read_text(), original)

    def test_unchanged_readme_is_not_rewritten(self):
        article = Article("Recent", "https://dev.to/enjoydarts/recent", dt.datetime(2026, 12, 23, tzinfo=UTC), "DEV")
        document = "<!-- LATEST_ARTICLES:START -->\n" + format_articles([article]) + "\n<!-- LATEST_ARTICLES:END -->"
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "README.md"
            path.write_text(document)
            before = path.stat().st_mtime_ns
            results = {feed.url: [] for feed in FEEDS}
            results[FEEDS[0].url] = [article]
            self.assertFalse(update_readme(path, lambda feed: results[feed.url]))
            self.assertEqual(path.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
