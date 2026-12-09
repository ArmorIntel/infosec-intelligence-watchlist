import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import autofix_feeds  # noqa: E402

NOW = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)


class CommitMessageTest(unittest.TestCase):
    def test_autofix_commit_message(self):
        fixes = [
            ("https://a.com/feed", autofix_feeds.replaced_reason("https://a.com/rss")),
            ("https://b.com/feed", autofix_feeds.abandoned_reason("2024-09-15T00:00:00+00:00", NOW)),
        ]
        self.assertEqual(autofix_feeds.commit_message(fixes, NOW), (
            "Fix dead and abandoned feeds (automatic, 2026-11)\n"
            "\n"
            "- https://a.com/feed: dead feed, replaced by https://a.com/rss\n"
            "- https://b.com/feed: nothing published for 25 months\n"))


# The CyberWire case (2026-12): the old feed, its htmlUrl and its parent path
# all answer HTTP 404 with an error page that advertises an RSS rendering of
# itself (no items, recent lastBuildDate). The real feed is on the homepage.
OLD_FEED = "https://thecyberwire.com/feeds/rss.xml"
ERROR_RSS = "https://thecyberwire.com/400-error-bad-request.rss"
REAL_RSS = "https://thecyberwire.com/index.rss"
RECENT = datetime.now(timezone.utc) - timedelta(days=5)
RFC822 = RECENT.strftime("%a, %d %b %Y %H:%M:%S GMT")

ERROR_PAGE = f"""<html><head><title>400 Error - Bad Request</title>
<link rel="alternate" href="https://thecyberwire.com/400-error-bad-request" hreflang="en-US" />
<link type="application/rss+xml" rel="alternate" title="400 Error - Bad Request" href="{ERROR_RSS}">
</head><body>Bad request</body></html>"""
HOME_PAGE = f"""<html><head><title>N2K CyberWire</title>
<link rel="alternate" href="https://thecyberwire.com/" hreflang="en-US" />
<link type="application/rss+xml" rel="alternate" title="N2K CyberWire" href="{REAL_RSS}">
</head><body>News</body></html>"""
ERROR_FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:atom="http://www.w3.org/2005/Atom" version="2.0">
  <channel>
    <title>400 Error - Bad Request</title>
    <link>https://thecyberwire.com/400-error-bad-request</link>
    <description>400 Error - Bad Request</description>
    <lastBuildDate>{RFC822}</lastBuildDate>
  </channel>
</rss>""".encode()
REAL_FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>N2K CyberWire | Cybersecurity News</title>
  <item><title>Story</title><link>https://thecyberwire.com/stories/1</link><pubDate>{RFC822}</pubDate></item>
</channel></rss>""".encode()

PAGES = {  # url -> (curl exit code, HTTP status, html)
    "https://thecyberwire.com/index.html": (0, 404, ERROR_PAGE),
    "https://thecyberwire.com/feeds/": (0, 404, ERROR_PAGE),
    "https://thecyberwire.com/": (0, 200, HOME_PAGE),
}
FEEDS = {ERROR_RSS: ERROR_FEED, REAL_RSS: REAL_FEED}


def fake_fetch_page(url, timeout):
    return PAGES.get(url, (0, 404, ERROR_PAGE))


def fake_download(url, timeout):
    if url in FEEDS:
        return {"url": url, "final_url": url, "_code": 200}, FEEDS[url]
    return {"url": url, "final_url": url, "status": "dead", "error": "HTTP 404"}, ERROR_PAGE.encode()


class CyberWireReplacementTest(unittest.TestCase):
    feed = {"url": OLD_FEED, "html": "https://thecyberwire.com/index.html", "final_url": OLD_FEED}

    def setUp(self):
        for target, fake in (("fetch_page", fake_fetch_page), ("download", fake_download)):
            patcher = mock.patch.object(autofix_feeds, target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_error_pages_are_not_used_for_discovery(self):
        found = autofix_feeds.candidates(self.feed, 5)
        self.assertNotIn(ERROR_RSS, found)
        self.assertEqual(found[0], REAL_RSS)

    def test_replacement_is_the_homepage_feed(self):
        new_url, res = autofix_feeds.find_replacement(self.feed, {autofix_feeds.norm(OLD_FEED)}, 183, 5)
        self.assertEqual(new_url, REAL_RSS)
        self.assertEqual(res["items"], 1)

    def test_error_feed_is_rejected(self):
        res = autofix_feeds.check_candidate(ERROR_RSS, 5)
        self.assertEqual(res["status"], "ok")  # valid XML, recent channel date...
        self.assertEqual(res["items"], 0)
        self.assertFalse(autofix_feeds.acceptable(res, 183))  # ...but not a real feed

    def test_no_replacement_when_only_error_feeds_exist(self):
        pages = {**PAGES, "https://thecyberwire.com/": (0, 200, ERROR_PAGE)}
        with mock.patch.object(autofix_feeds, "fetch_page", side_effect=lambda u, t: pages.get(u, (0, 404, ERROR_PAGE))):
            new_url, _ = autofix_feeds.find_replacement(self.feed, {autofix_feeds.norm(OLD_FEED)}, 183, 5)
        self.assertIsNone(new_url)


class AcceptableTest(unittest.TestCase):
    def ok(self, **kw):
        return {"status": "ok", "items": 3, "latest": RECENT.isoformat(), "feed_title": "Security news", **kw}

    def test_active_feed_is_accepted(self):
        self.assertTrue(autofix_feeds.acceptable(self.ok(), 183))

    def test_zero_items_is_rejected(self):
        self.assertFalse(autofix_feeds.acceptable(self.ok(items=0), 183))

    def test_old_feed_is_rejected(self):
        old = (RECENT - timedelta(days=400)).isoformat()
        self.assertFalse(autofix_feeds.acceptable(self.ok(latest=old), 183))

    def test_error_titles_are_rejected(self):
        for title in ("400 Error - Bad Request", "404 Not Found", "Page not found", "403 Forbidden", "Error"):
            with self.subTest(title=title):
                self.assertFalse(autofix_feeds.acceptable(self.ok(feed_title=title), 183))

    def test_normal_titles_are_accepted(self):
        for title in ("404 Media", "Errata Security", "Forbidden Knowledge", "Not Found Yet Podcast"):
            with self.subTest(title=title):
                self.assertTrue(autofix_feeds.acceptable(self.ok(feed_title=title), 183))


if __name__ == "__main__":
    unittest.main()
