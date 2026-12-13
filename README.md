# Briefy

A self-hosted daily briefing in an Instagram-style web app. One Python service, no build step.

It is meant as a starting point: fork it and add your own sources, stories and alerts.

## What it does
- **Feed.** Collects GitHub Trending, Hacker News, AI and security blogs, Reddit and your own RSS feeds,
  then has an LLM pick and summarise the best. Stories are never repeated. Save and comment on posts,
  or swipe through them full screen.
- **Daily brief** on Telegram: weather, upcoming deadlines and the top takeaways.
- **To-dos and deadlines** with live countdowns.
- **Watch list.** Alerts for page changes, keywords, price drops, GitHub releases, RSS items,
  YouTube uploads and `.ics` calendar changes.
- **Read later.** Paste a link, get a short summary.

The LLM step tries several OpenAI-compatible providers in turn and falls back to a plain formatter,
so it keeps working without any key.

## Run it
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # set BRIEFY_PASSWORD at least
python main.py serve        # http://localhost:8085
```
On Ubuntu, `sudo bash deploy/install.sh` installs it as a systemd service.
`python main.py check` tests your keys.

## Layout
```
main.py            CLI: serve · brief · refresh · check
briefy/
  server.py        FastAPI app: JSON API and login
  scheduler.py     daily brief and feed jobs
  pipeline.py      collect → skip seen → curate → store
  sources.py       where stories come from
  curate.py        prompt building and provider fallback
  watch.py         watch list and read later
  watchers.py      one function per watch type
  telegram.py · weather.py · db.py · config.py · net.py
web/               plain HTML, CSS and ES modules
tests/             python -m unittest discover -s tests
```

## Make it yours
- **New feed source:** add a `FeedSource` line in `briefy/sources.py`.
- **New watch type:** write `def mine(watch, state)` in `briefy/watchers.py`, return `(state, message_or_None)`
  and add it to `KINDS`. The UI picks it up.
