"""Offline unit tests: python -m unittest discover -s tests -v"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import feedparser  # noqa: E402

from briefy import curate, sources, telegram, weather  # noqa: E402
from briefy.config import ProviderConfig, load_settings  # noqa: E402
from briefy.models import Item  # noqa: E402
from briefy.textutil import canonical_url, find_github_repo, github_repo_url, safe_url  # noqa: E402

ZONE = ZoneInfo("UTC")
NOW = datetime(2026, 11, 16, 7, 45, tzinfo=ZONE)


def make_items() -> list[Item]:
    items = []
    for pool, prefix, count in (("github", "gh", 14), ("dev", "hn", 18), ("ai", "ai", 20), ("models", "hf", 8),
                                ("security", "sec", 12), ("freebies", "fr", 10), ("world", "lm", 10)):
        for n in range(count):
            items.append(Item(pool=pool, source_key=f"{prefix}{n % 2}", source=f"Src {prefix}",
                              title=f"{pool} story number {n} with a reasonably descriptive title",
                              url=f"https://example.com/{pool}/{n}", snippet="lorem ipsum dolor sit amet " * 20,
                              score=100 - n, rank=n,
                              github_url=f"https://github.com/acme/{pool}{n}" if pool == "github" else None))
    return items


class TextUtilTests(unittest.TestCase):
    def test_github_repo_url(self):
        self.assertEqual(github_repo_url("https://github.com/acme/rocket/blob/main/x.py"), "https://github.com/acme/rocket")
        self.assertEqual(github_repo_url("https://www.github.com/acme/rocket.git"), "https://github.com/acme/rocket")
        self.assertIsNone(github_repo_url("https://github.com/features/copilot"))
        self.assertIsNone(github_repo_url("https://github.com/acme"))
        self.assertIsNone(github_repo_url("https://gist.github.com/acme/123"))

    def test_find_github_repo_in_content(self):
        html = '<p>See <a href="https://github.com/sponsors/x">x</a> and <a href="https://github.com/org/tool">repo</a></p>'
        self.assertEqual(find_github_repo("https://blog.example.com/post", html), "https://github.com/org/tool")

    def test_safe_url_blocks_scripts(self):
        self.assertIsNone(safe_url("javascript:alert(1)"))
        self.assertIsNone(safe_url("/relative/path"))
        self.assertEqual(safe_url(" https://ok.example/a "), "https://ok.example/a")

    def test_canonical_url(self):
        self.assertEqual(canonical_url("http://www.Example.com/a/?utm_source=x&id=3#frag"),
                         canonical_url("https://example.com/a?id=3"))


class JsonExtractionTests(unittest.TestCase):
    def test_fenced_json(self):
        data = curate.extract_json_object('Sure!\n```json\n{"ai_world": [], "telegram_highlights": ["a"]}\n```')
        self.assertEqual(data["telegram_highlights"], ["a"])

    def test_reasoning_text_with_braces_before_json(self):
        text = '<think>I must output {"ok": true}?</think> Plan: {"x": 1} then {"github_projects": [{"id": "G1"}],}'
        self.assertEqual(curate.extract_json_object(text)["github_projects"][0]["id"], "G1")

    def test_rejects_garbage(self):
        with self.assertRaises(curate.InvalidOutput):
            curate.extract_json_object("I cannot help with that.")
        with self.assertRaises(curate.InvalidOutput):
            curate.extract_json_object('{"unrelated": 1}')


class CurationTests(unittest.TestCase):
    def setUp(self):
        self.cands = curate.Candidates(make_items(), NOW)

    def test_ids_are_assigned_per_pool(self):
        self.assertIn("G1", self.cands.index)
        self.assertIn("N10", self.cands.index)
        self.assertEqual(self.cands.index["G1"].pool, "github")

    def test_payload_respects_budget(self):
        for budget in (6000, 11000, 20000):
            text = self.cands.payload(budget)
            self.assertLessEqual(len(text), budget)
            for pool_heading in ("GITHUB", "TECH & DEV", "AI —", "MODELS", "SECURITY", "FREEBIES", "WORLD"):
                self.assertIn(pool_heading, text)
        self.assertNotIn("https://", self.cands.payload(20000))  # URLs never reach the LLM

    def test_resolve_maps_ids_and_drops_bad_ones(self):
        data = {
            "github_projects": [{"id": "G1", "title": "Rocket", "summary": "Fast.", "tag": "Rust"},
                                {"id": "G1", "title": "dup"}, {"id": "Z9", "title": "ghost"}],
            "ai_world": [{"id": "[A2]", "title": "Model", "summary": "New model."}, {"id": "a3"}],
            "tech_dev": [{"id": "D1"}, {"id": "D2"}],
            "hacks_jailbreaks": [{"id": "S1", "summary": "CVE."}],
            "world_news": [{"id": "N1", "title": "Politique", "summary": "Translated."}],
            "telegram_highlights": ["- 🤖 First", "2) 🛡️ Second", 42],
        }
        sections, highlights = curate.resolve(data, self.cands)
        self.assertEqual([c.id for c in sections["github_projects"]], ["G1"])
        self.assertEqual(sections["github_projects"][0].github_url, "https://github.com/acme/github0")
        self.assertEqual(sections["github_projects"][0].source_url, self.cands.index["G1"].url)
        self.assertEqual([c.id for c in sections["ai_world"]], ["A2", "A3"])
        self.assertEqual(highlights, ["🤖 First", "🛡️ Second"])

    def test_resolve_rejects_thin_output(self):
        with self.assertRaises(curate.InvalidOutput):
            curate.resolve({"ai_world": [{"id": "A1"}]}, self.cands)

    def test_fallback_has_no_duplicates(self):
        sections = curate.fallback_sections(self.cands)
        ids = [c.id for cards in sections.values() for c in cards]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(sections["world_news"]), 4)
        self.assertTrue(curate.fallback_highlights(sections))


class RouterTests(unittest.TestCase):
    @staticmethod
    def provider(name, key="k"):
        return ProviderConfig(name=name, label=name.title(), base_url="https://x.invalid/v1", api_key=key,
                              model="m", max_input_chars=9000, max_tokens=100, reasoning_effort="",
                              json_mode=True, temperature=0.3)

    def test_failover_chain(self):
        cands = curate.Candidates(make_items(), NOW)
        good = ('{"github_projects":[{"id":"G1"},{"id":"G2"}],"ai_world":[{"id":"A1"},{"id":"A2"}],'
                '"tech_dev":[{"id":"D1"}],"world_news":[{"id":"N1"},{"id":"N2"}],"telegram_highlights":["x"]}')
        replies = {"broken": RuntimeError("HTTP 500"), "chatty": "Sorry, no JSON today.", "good": good}

        class FakeRouter(curate.LLMWaterfallRouter):
            def _complete(self, provider, system, user):
                self.seen_budget = len(user)
                reply = replies[provider.name]
                if isinstance(reply, Exception):
                    raise reply
                return reply

        router = FakeRouter([self.provider("nokey", key=""), self.provider("broken"),
                             self.provider("chatty"), self.provider("good")])
        outcome = router.run("system", lambda b: cands.payload(b), lambda d: curate.resolve(d, cands))
        self.assertIsNotNone(outcome)
        (_sections, _highlights), winner = outcome
        self.assertEqual(winner.name, "good")
        self.assertEqual([(a["provider"], a["ok"], a["skipped"]) for a in router.attempts],
                         [("Nokey", False, True), ("Broken", False, False), ("Chatty", False, False), ("Good", True, False)])
        self.assertLessEqual(router.seen_budget, 9000)

    def test_all_fail_returns_none(self):
        class DeadRouter(curate.LLMWaterfallRouter):
            def _complete(self, provider, system, user):
                raise TimeoutError

        router = DeadRouter([self.provider("a"), self.provider("b")])
        self.assertIsNone(router.run("s", lambda b: "u", lambda d: d))


class WeatherTests(unittest.TestCase):
    def test_parse_location(self):
        hours = [f"2026-11-16T{h:02d}:00" for h in range(24)]
        block = {
            "current": {"temperature_2m": 6.4, "apparent_temperature": 3.9, "weather_code": 61, "is_day": 0,
                        "wind_speed_10m": 12},
            "hourly": {"time": hours, "temperature_2m": [float(h) for h in range(24)],
                       "precipitation_probability": [70 if h == 18 else 10 for h in range(24)],
                       "weather_code": [3] * 24, "is_day": [1 if 8 <= h < 17 else 0 for h in range(24)]},
            "daily": {"time": ["2026-11-16"], "temperature_2m_min": [3.2], "temperature_2m_max": [11.6],
                      "precipitation_probability_max": [70], "sunrise": ["2026-11-16T08:01"],
                      "sunset": ["2026-11-16T17:09"]},
        }
        settings = load_settings(env_file=Path("does-not-exist.env"))
        loc = weather.parse_location(settings.locations[0], block, 8, 18)
        self.assertEqual((loc.now_temp, loc.now_feels, loc.now_emoji), (6, 4, "🌧️"))
        self.assertEqual((loc.morning.temp, loc.evening.temp, loc.evening.rain_prob), (8, 18, 70))
        self.assertEqual((loc.t_min, loc.t_max, loc.sunrise), (3, 12, "08:01"))
        self.assertEqual(loc.peak_rain, 70)
        self.assertIn("umbrella", weather.weather_tip([loc]))


HN_RSS = """<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>Show HN: Rocket &amp; friends</title><link>https://github.com/foo/bar</link>
<comments>https://news.ycombinator.com/item?id=1</comments>
<description><![CDATA[<p>Article URL: <a href="https://github.com/foo/bar">https://github.com/foo/bar</a></p>
<p>Comments URL: <a href="https://news.ycombinator.com/item?id=1">x</a></p><p>Points: 321</p><p># Comments: 45</p>]]></description>
<pubDate>Mon, 16 Nov 2026 05:00:00 +0000</pubDate></item></channel></rss>"""

REDDIT_ATOM = """<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>
<category term="netsec" label="r/netsec"/><id>t3_abc</id>
<content type="html">&lt;!-- SC_OFF --&gt;&lt;div class=&quot;md&quot;&gt;&lt;p&gt;Writeup of a 1-month free trial abuse&lt;/p&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt; submitted by &lt;a href=&quot;https://www.reddit.com/user/x&quot;&gt; /u/x &lt;/a&gt; &lt;span&gt;&lt;a href=&quot;https://github.com/acme/exploit-kit/blob/main/README.md&quot;&gt;[link]&lt;/a&gt;&lt;/span&gt; &lt;span&gt;&lt;a href=&quot;https://www.reddit.com/r/netsec/comments/abc/x/&quot;&gt;[comments]&lt;/a&gt;&lt;/span&gt;</content>
<link href="https://www.reddit.com/r/netsec/comments/abc/x/"/><updated>2026-11-16T05:00:00+00:00</updated>
<title>New exploit kit</title></entry></feed>"""

TRENDING_HTML = """<article class="Box-row"><h2 class="h3"><a href="/acme/rocket">acme / rocket</a></h2>
<p class="col-9">Blazing fast thing</p><span itemprop="programmingLanguage">Rust</span>
<a href="/acme/rocket/stargazers">12,345</a><span class="float-sm-right">1,234 stars today</span></article>
<article class="Box-row"><h2><a href="/sponsors/acme">nope</a></h2></article>"""


class SourceParsingTests(unittest.TestCase):
    def test_hn_entry(self):
        src = next(f for f in sources.FEEDS if f.key == "show_hn")
        item = sources.parse_feed_entry(src, feedparser.parse(HN_RSS).entries[0], 0)
        self.assertEqual(item.title, "Show HN: Rocket & friends")
        self.assertEqual((item.score, item.comments), (321, 45))
        self.assertEqual(item.github_url, "https://github.com/foo/bar")
        self.assertEqual(item.discussion_url, "https://news.ycombinator.com/item?id=1")
        self.assertEqual(item.snippet, "")

    def test_reddit_link_post(self):
        sub = next(s for s in sources.REDDIT_SUBS if s.name == "netsec")
        item = sources.parse_reddit_entry(sub, feedparser.parse(REDDIT_ATOM).entries[0], 0)
        self.assertEqual(item.url, "https://github.com/acme/exploit-kit/blob/main/README.md")
        self.assertEqual(item.discussion_url, "https://www.reddit.com/r/netsec/comments/abc/x/")
        self.assertEqual(item.github_url, "https://github.com/acme/exploit-kit")
        self.assertTrue(item.perk)
        self.assertEqual(item.source, "r/netsec")

    def test_trending_parser(self):
        items = sources.parse_trending(TRENDING_HTML)
        self.assertEqual(len(items), 1)
        repo = items[0]
        self.assertEqual((repo.title, repo.language, repo.score, repo.stars_total),
                         ("acme/rocket", "Rust", 1234, 12345))

    def test_dedupe_merges_discussion(self):
        a = Item(pool="github", source_key="gh", source="GitHub Trending", title="foo/bar",
                 url="https://github.com/foo/bar", github_url="https://github.com/foo/bar")
        b = Item(pool="dev", source_key="hn", source="Hacker News", title="Show HN",
                 url="https://github.com/foo/bar/", discussion_url="https://news.ycombinator.com/item?id=1")
        merged = sources.dedupe([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].discussion_url, "https://news.ycombinator.com/item?id=1")


class TelegramTests(unittest.TestCase):
    def test_brief_escapes_and_lists_deadlines(self):
        ctx = {"date_short": "Mon 16 Nov", "weather": weather.WeatherReport(ok=False), "now": NOW,
               "highlights": ["<b>bold</b> & co"],
               "deadlines": [{"title": "Ship release", "due": NOW + timedelta(days=3, hours=5)}]}
        text = telegram.build_brief(ctx, "https://briefy.example.com/")
        self.assertIn("&lt;b&gt;bold&lt;/b&gt; &amp; co", text)
        self.assertIn("Ship release in 3d 5h", text)
        self.assertTrue(text.rstrip().endswith("https://briefy.example.com/"))

    def test_countdown(self):
        self.assertEqual(telegram.countdown(timedelta(days=2, hours=4, minutes=5)), "2d 4h")
        self.assertEqual(telegram.countdown(timedelta(hours=3, minutes=7)), "3h 07m")
        self.assertEqual(telegram.countdown(timedelta(minutes=42)), "42 min")


class ConfigTests(unittest.TestCase):
    def test_custom_provider_and_caps(self):
        env = {"LLM_PROVIDERS": "custom,groq", "CUSTOM_API_KEY": "k", "CUSTOM_BASE_URL": "https://c.example/v1",
               "CUSTOM_MODEL": "c-1", "GROQ_API_KEY": "g", "LLM_MAX_INPUT_CHARS": "15000",
               "TELEGRAM_CHAT_ID": "1, -100200"}
        with mock.patch.dict(os.environ, env):
            settings = load_settings(env_file=Path("does-not-exist.env"))
        custom, groq = settings.providers
        self.assertEqual((custom.label, custom.model, custom.max_input_chars), ("Custom", "c-1", 15000))
        self.assertEqual((groq.max_input_chars, groq.reasoning_effort), (11000, "low"))
        self.assertEqual(settings.telegram_chat_ids, ("1", "-100200"))


if __name__ == "__main__":
    unittest.main()
