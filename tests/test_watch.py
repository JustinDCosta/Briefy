import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from briefy import watchers
from briefy.watch import Watcher


def page(body):
    return mock.patch.object(watchers, "fetch", lambda url, limit=0, seconds=0: body)


class Checks(unittest.TestCase):
    def test_price_drop(self):
        watch = {"target": "http://x", "arg": "50"}
        with page('{"price":"60.00"}'):
            state, message = watchers.price(watch, {})
        self.assertIsNone(message)
        with page("<b>45,00 €</b>"):
            self.assertIn("dropped", watchers.price(watch, state)[1])

    def test_keyword_appears(self):
        watch = {"target": "http://x", "arg": "in stock"}
        with page("sold out"):
            state, _ = watchers.page(watch, {})
        with page("<p>In stock</p>"):
            self.assertIn("appears", watchers.page(watch, state)[1])

    def test_calendar_change(self):
        stamp = f"{date.today():%Y%m%d}"
        event = lambda place: (f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:1\nDTSTART:{stamp}T090000\n"
                               f"SUMMARY:Meeting\nLOCATION:{place}\nEND:VEVENT\nEND:VCALENDAR\n")
        watch = {"target": "http://x", "arg": ""}
        with page(event("A")):
            state, message = watchers.calendar(watch, {})
        self.assertIsNone(message)
        with page(event("B")):
            self.assertIn("changed", watchers.calendar(watch, state)[1])

    def test_only_web_urls(self):
        with self.assertRaises(ValueError):
            watchers.fetch("file:///etc/passwd")

    def test_broken_markup_is_fast(self):
        watchers.text_of("<!--" * 100_000)
        watchers.text_of("<" * 100_000)


class Service(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = mock.Mock(db_path=Path(self.tmp.name) / "db", telegram_enabled=True, providers=())
        self.watcher = Watcher(self.settings)

    def test_failing_watch_alerts_once_and_is_retried(self):
        wid = self.watcher.add("page", "http://x")
        with mock.patch.object(watchers, "fetch", side_effect=OSError("down")), \
                mock.patch("briefy.telegram.send_briefing", return_value=False):
            for _ in range(7):
                self.watcher.check(wid)
        self.assertEqual([a["sent"] for a in self.watcher.query("SELECT * FROM watch_alerts")], [0])
        with mock.patch("briefy.telegram.send_briefing", return_value=True) as send:
            self.watcher.flush()
        send.assert_called_once()

    def test_bad_input_is_refused(self):
        for kind, target in (("page", "javascript:alert(1)"), ("nope", "x"), ("release", "")):
            with self.assertRaises(ValueError):
                self.watcher.add(kind, target)

    def test_summary_goes_through_the_real_parser(self):
        provider = mock.Mock(api_key="k", max_input_chars=1000, label="L", model="m")
        self.watcher.settings.providers, self.watcher.settings.llm_timeout = (provider,), 5
        with mock.patch("briefy.curate.LLMWaterfallRouter._complete", return_value='{"telegram_highlights": ["A.", "B."]}'):
            self.assertEqual(self.watcher._summary("t", "text"), "A. B.")

    def test_saved_link_waits_until_a_provider_answers(self):
        self.watcher.save("http://x/a")
        with page("<title>Hi</title><article>" + "word " * 80 + "</article>"):
            self.watcher.summarise_pending()
            self.assertEqual(self.watcher.query("SELECT summary FROM later")[0]["summary"], "")
            with mock.patch.object(Watcher, "_summary", return_value="short"):
                self.watcher.summarise_pending()
        self.assertEqual(self.watcher.query("SELECT summary FROM later")[0]["summary"], "short")


if __name__ == "__main__":
    unittest.main()
