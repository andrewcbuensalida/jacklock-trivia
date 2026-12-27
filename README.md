# JackLock trivia feed

Fun-fact trivia cards for the JackLock app, where kids in a car read a short fact and answer a
question about it to earn screen time.

`cards.json` is the feed the app downloads. New cards are added every week: Claude writes them, a
separate fact-checking pass keeps, fixes or drops each one, and near-duplicates are filtered out.

Each card has an `id`, an age `level` (`6-8`, `9-12`, `13+`), a `topic`, the `fact`, a `question`,
the `answer`, three `wrong` answers and a one-line `explanation`.

Spotted a mistake? The app has a "Report a mistake" button that hides the card on that phone.

## Writing new cards

```bash
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt pytest
.venv/bin/python -m pytest -q test_generate.py
.venv/bin/python -u generate.py --per-level 17   # about 50 new cards
```

`generate.py` reads the Anthropic API key from `~/.config/jacklock/anthropic_api_key` (never
committed), writes cards with Claude, fact-checks each batch in a separate pass, drops invalid
cards and near-duplicates, and appends the survivors to `cards.json`. A weekly scheduled job runs
it and pushes the result.
