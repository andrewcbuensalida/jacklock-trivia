#!/usr/bin/env python3
"""Write new JackLock trivia cards with Claude, fact-check them in a second pass, and add the ones
that survive to cards.json.

    .venv/bin/python generate.py --per-level 17          # weekly top-up (about 50 cards)
    .venv/bin/python generate.py --per-level 340          # starter bank (about 1,000 cards)

The API key is read from ~/.config/jacklock/anthropic_api_key (never committed anywhere).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

MODEL = "claude-opus-5-5"
KEY_FILE = Path.home() / ".config/jacklock/anthropic_api_key"
DEFAULT_OUT = Path(__file__).with_name("cards.json")

# Opus 5.5 list prices, per million tokens. Used for the running cost estimate and the budget stop.
PRICE_IN, PRICE_OUT = 4.00, 20.00

LEVELS = {
    "6-8": "ages 6 to 8: very short sentences, everyday words, one simple idea",
    "9-12": "ages 9 to 12: clear sentences, can include a number or a name, one surprising idea",
    "13+": "ages 13 and up: richer vocabulary, can explain a cause or a process",
}
TOPICS = [
    "animals", "space", "the human body", "earth and weather", "oceans",
    "geography and countries", "history", "science and inventions", "plants and food",
    "sports and games",
]
BATCH = 20

MAX_FACT, MAX_QUESTION, MAX_ANSWER, MAX_EXPLANATION = 420, 170, 70, 220


class CardDraft(BaseModel):
    fact: str = Field(description="2 to 4 sentences a kid reads first. Must contain the answer.")
    question: str = Field(description="One question answerable only from the fact.")
    answer: str = Field(description="The correct answer, short.")
    wrong: list[str] = Field(description="Exactly 3 plausible but clearly wrong answers.")
    explanation: str = Field(description="One sentence shown after answering.")


class CardBatch(BaseModel):
    cards: list[CardDraft]


class Verdict(BaseModel):
    index: int
    verdict: Literal["ok", "fix", "drop"]
    reason: str
    fixed: CardDraft | None = Field(default=None, description="Corrected card when verdict is fix.")


class Review(BaseModel):
    verdicts: list[Verdict]


WRITER_SYSTEM = """You write trivia cards for a kids' app. A kid reads a short fun fact, the fact \
disappears, then they answer a multiple-choice question about it. Rules:
- Every fact must be true, widely documented, and not disputed. If unsure, pick a different fact.
- The question must be answerable from the fact alone, and the fact must state the answer plainly.
- Wrong answers are plausible for a kid who skimmed, but clearly wrong for one who read it.
- Original wording. Kid-appropriate: no gore, violence, scary medical detail, politics, religion \
debates, brands, or living people.
- Prefer surprising, memorable facts over textbook definitions."""

CHECKER_SYSTEM = """You fact-check trivia cards for a kids' app before they are published. For each \
card decide: "ok" if the fact is true, uncontroversial and the question, answer and wrong answers \
are correct; "fix" if it is close but needs a correction (return the corrected card in `fixed`); \
"drop" if the fact is false, disputed, misleading, too obscure to verify, not kid-appropriate, or \
any wrong answer could also be argued correct. Be strict: when in doubt, drop."""


@dataclass
class Spend:
    input_tokens: int = 0
    output_tokens: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, usage) -> None:
        with self.lock:
            self.input_tokens += usage.input_tokens or 0
            self.output_tokens += usage.output_tokens or 0

    @property
    def dollars(self) -> float:
        return self.input_tokens / 1e6 * PRICE_IN + self.output_tokens / 1e6 * PRICE_OUT


# ---------- pure helpers (unit tested) ----------

def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def words(text: str) -> set[str]:
    return {w for w in normalize(text).split() if len(w) > 2}


def card_id(level: str, topic: str, question: str) -> str:
    digest = hashlib.sha1(f"{level}|{topic}|{normalize(question)}".encode()).hexdigest()[:12]
    return f"{level.replace('+', 'plus')}-{digest}"


def is_valid(draft: CardDraft) -> bool:
    options = [draft.answer, *draft.wrong]
    if len(draft.wrong) != 3:
        return False
    if len({normalize(o) for o in options}) != 4 or any(not normalize(o) for o in options):
        return False
    if len(draft.fact) > MAX_FACT or len(draft.question) > MAX_QUESTION:
        return False
    if any(len(o) > MAX_ANSWER for o in options) or len(draft.explanation) > MAX_EXPLANATION:
        return False
    # The answer has to be findable in the fact, or the "did you read it" check is unfair.
    answer_words = words(draft.answer)
    return not answer_words or bool(answer_words & words(draft.fact)) or normalize(draft.answer) in normalize(draft.fact)


def is_duplicate(draft: CardDraft, existing: list[dict], threshold: float = 0.6) -> bool:
    new_q, new_f = words(draft.question), words(draft.fact)
    for card in existing:
        for new, old in ((new_q, words(card["question"])), (new_f, words(card["fact"]))):
            if new and old and len(new & old) / len(new | old) >= threshold:
                return True
    return False


def load_bank(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {"version": 0, "updated_at": None, "cards": []}


def save_bank(path: Path, bank: dict) -> None:
    bank["version"] += 1
    bank["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(bank, indent=1, ensure_ascii=False) + "\n")
    tmp.replace(path)


# ---------- Claude calls ----------

def call(client: anthropic.Anthropic, spend: Spend, system: str, prompt: str, schema, effort: str):
    response = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=system,
        output_config={"effort": effort},
        messages=[{"role": "user", "content": prompt}],
        output_format=schema,
    )
    spend.add(response.usage)
    if response.stop_reason == "refusal" or response.parsed_output is None:
        return None
    return response.parsed_output


def write_batch(client, spend, level, topic, count, avoid: list[str]) -> list[CardDraft]:
    avoid_text = "\n".join(f"- {q}" for q in avoid[-120:]) or "(none yet)"
    prompt = (
        f"Write {count} new trivia cards about {topic} for {LEVELS[level]}.\n"
        f"Do not repeat or closely resemble any of these existing questions:\n{avoid_text}"
    )
    batch = call(client, spend, WRITER_SYSTEM, prompt, CardBatch, "medium")
    return batch.cards if batch else []


def check_batch(client, spend, level, drafts: list[CardDraft]) -> list[CardDraft]:
    listing = json.dumps([{"index": i, **d.model_dump()} for i, d in enumerate(drafts)], ensure_ascii=False)
    prompt = f"Audience: {LEVELS[level]}.\nReturn one verdict per card.\n\nCards:\n{listing}"
    review = call(client, spend, CHECKER_SYSTEM, prompt, Review, "high")
    if not review:
        return []
    kept = []
    for v in review.verdicts:
        if not 0 <= v.index < len(drafts):
            continue
        if v.verdict == "ok":
            kept.append(drafts[v.index])
        elif v.verdict == "fix" and v.fixed:
            kept.append(v.fixed)
    return kept


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--per-level", type=int, required=True, help="new cards to aim for per age level")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--budget", type=float, default=15.0, help="stop starting new work past this many dollars")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    client = anthropic.Anthropic(api_key=KEY_FILE.read_text().strip(), max_retries=4)
    bank = load_bank(args.out)
    spend = Spend()
    lock = threading.Lock()
    added = dropped = 0

    jobs = []
    for level in LEVELS:
        per_topic, extra = divmod(args.per_level, len(TOPICS))
        for i, topic in enumerate(TOPICS):
            want = per_topic + (1 if i < extra else 0)
            while want > 0:
                jobs.append((level, topic, min(BATCH, want)))
                want -= BATCH

    def run(job):
        level, topic, count = job
        if spend.dollars > args.budget:
            return level, topic, [], 0
        with lock:
            avoid = [c["question"] for c in bank["cards"] if c["level"] == level and c["topic"] == topic]
        drafts = [d for d in write_batch(client, spend, level, topic, count, avoid) if is_valid(d)]
        checked = [d for d in check_batch(client, spend, level, drafts) if is_valid(d)] if drafts else []
        return level, topic, checked, count - len(checked)

    with ThreadPoolExecutor(args.workers) as pool:
        futures = [pool.submit(run, job) for job in jobs]
        for done, future in enumerate(as_completed(futures), 1):
            try:
                level, topic, checked, lost = future.result()
            except anthropic.APIError as error:
                print(f"batch failed: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
                continue
            with lock:
                same = [c for c in bank["cards"] if c["level"] == level and c["topic"] == topic]
                for draft in checked:
                    if is_duplicate(draft, same):
                        lost += 1
                        continue
                    card = {"id": card_id(level, topic, draft.question), "level": level, "topic": topic,
                            **draft.model_dump(), "added": datetime.now(timezone.utc).date().isoformat()}
                    bank["cards"].append(card)
                    same.append(card)
                    added += 1
                dropped += lost
                save_bank(args.out, bank)  # save as we go so a crash keeps finished batches
            print(f"[{done}/{len(jobs)}] {level} {topic}: +{len(checked)}  total added {added}, "
                  f"dropped {dropped}, spend ${spend.dollars:.2f}", flush=True)

    print(f"DONE: added {added}, dropped {dropped}, bank now {len(bank['cards'])} cards, "
          f"tokens in {spend.input_tokens} out {spend.output_tokens}, about ${spend.dollars:.2f}", flush=True)
    return 0 if added else 1


if __name__ == "__main__":
    sys.exit(main())
