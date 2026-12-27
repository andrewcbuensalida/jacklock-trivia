# JackLock trivia feed

Fun-fact trivia cards for the JackLock app, where kids in a car read a short fact and answer a
question about it to earn screen time.

`cards.json` is the feed the app downloads. New cards are added every week: Claude writes them, a
separate fact-checking pass keeps, fixes or drops each one, and near-duplicates are filtered out.

Each card has an `id`, an age `level` (`6-8`, `9-12`, `13+`), a `topic`, the `fact`, a `question`,
the `answer`, three `wrong` answers and a one-line `explanation`.

Spotted a mistake? The app has a "Report a mistake" button that hides the card on that phone.
