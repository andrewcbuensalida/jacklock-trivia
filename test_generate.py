from generate import CardDraft, card_id, is_duplicate, is_valid, load_bank, save_bank


def draft(**overrides):
    base = dict(
        fact="An octopus has three hearts. Two pump blood to the gills and one pumps it to the body.",
        question="How many hearts does an octopus have?",
        answer="Three",
        wrong=["One", "Two", "Eight"],
        explanation="Two hearts serve the gills and one serves the rest of the body.",
    )
    base.update(overrides)
    return CardDraft(**base)


def test_valid_card():
    assert is_valid(draft())


def test_needs_exactly_three_distinct_wrong_answers():
    assert not is_valid(draft(wrong=["One", "Two"]))
    assert not is_valid(draft(wrong=["One", "One", "Eight"]))
    assert not is_valid(draft(wrong=["three", "Two", "Eight"]))  # wrong answer equals the answer


def test_answer_must_appear_in_fact():
    assert not is_valid(draft(answer="Nine", wrong=["One", "Two", "Eight"]))


def test_length_limits():
    assert not is_valid(draft(fact="x " * 300))
    assert not is_valid(draft(answer="a" * 100))


def test_duplicate_detection():
    existing = [{"question": "How many hearts does an octopus have?", "fact": "Octopuses have three hearts."}]
    assert is_duplicate(draft(), existing)
    other = draft(fact="A blue whale's heart is as big as a small car.", question="How big is a blue whale's heart?",
                  answer="A small car", wrong=["A football", "A house", "A shoe"])
    assert not is_duplicate(other, existing)


def test_card_id_is_stable_and_level_scoped():
    assert card_id("9-12", "animals", "How many hearts?") == card_id("9-12", "animals", "how many HEARTS")
    assert card_id("9-12", "animals", "How many hearts?") != card_id("6-8", "animals", "How many hearts?")
    assert "+" not in card_id("13+", "animals", "q")


def test_bank_round_trip(tmp_path):
    path = tmp_path / "cards.json"
    bank = load_bank(path)
    assert bank["cards"] == [] and bank["version"] == 0
    bank["cards"].append({"id": "x"})
    save_bank(path, bank)
    again = load_bank(path)
    assert again["version"] == 1 and again["cards"] == [{"id": "x"}] and again["updated_at"]
