from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.plan_review import note
from backend.plan_review.contract import MAX_NOTE_WORDS

HIGHLIGHTS = [{
    "rank": 1, "kind": "injury", "session_exercise_id": 10, "exercise_name": "Box squat",
    "before_exercise_name": "Squat", "detail": "3x10 → 3x12", "reason_en": "knee pain",
    "quote": "my knee hurts", "joint": "knee",
}]


def reply(text, stop_reason="end_turn", model="claude-sonnet-5-5"):
    parsed = SimpleNamespace(text=text) if text is not None else None
    return SimpleNamespace(parsed_output=parsed, stop_reason=stop_reason, model=model,
                           stop_details=SimpleNamespace(category="x"))


@pytest.fixture
def fake(monkeypatch):
    parse = MagicMock()
    monkeypatch.setattr(note.client.beta.messages, "parse", parse)
    record = MagicMock()
    monkeypatch.setattr(note, "record_claude", record)
    return SimpleNamespace(parse=parse, record=record)


def test_prompt_contains_highlights_and_not_name(fake):
    fake.parse.return_value = reply("Hi ma, short note")
    text, model = note.write_note(HIGHLIGHTS, "Priya", "female", "usr_1")
    assert text == "Hi ma, short note" and model == "claude-sonnet-5-5"
    kwargs = fake.parse.call_args.kwargs
    content = kwargs["messages"][0]["content"]
    assert "Box squat" in content and "Squat" in content and "3x10 → 3x12" in content
    assert "knee pain" in content and "gender: female" in content
    assert "Priya" not in content
    assert kwargs["fallbacks"] == "default" and kwargs["model"] == note.MODEL
    fake.record.assert_called_once()
    assert fake.record.call_args.args[1] == "plan_review_note"
    assert fake.record.call_args.kwargs["user_id"] == "usr_1"


def test_no_shortening_within_limit(fake):
    fake.parse.return_value = reply(" ".join(["w"] * MAX_NOTE_WORDS))
    note.write_note(HIGHLIGHTS, None, None, "u")
    assert fake.parse.call_count == 1


def test_shortening_when_over_and_shorter_kept(fake):
    long = " ".join(["w"] * (MAX_NOTE_WORDS + 20))
    short = " ".join(["w"] * 50)
    fake.parse.side_effect = [reply(long), reply(short)]
    text, _ = note.write_note(HIGHLIGHTS, None, "male", "u")
    assert text == short
    assert fake.parse.call_count == 2
    assert [c.args[1] for c in fake.record.call_args_list] == ["plan_review_note", "plan_review_note_shorten"]


def test_longer_rewrite_is_discarded(fake):
    long = " ".join(["w"] * (MAX_NOTE_WORDS + 5))
    longer = " ".join(["w"] * (MAX_NOTE_WORDS + 30))
    fake.parse.side_effect = [reply(long), reply(longer)]
    assert note.write_note(HIGHLIGHTS, None, None, "u")[0] == long


def test_refusal_raises_but_is_recorded(fake):
    fake.parse.return_value = reply(None, stop_reason="refusal")
    with pytest.raises(note.PlanReviewNoteRefusedError):
        note.write_note(HIGHLIGHTS, None, None, "u")
    fake.record.assert_called_once()


def test_fallback_note_greeting_and_length():
    highlights = HIGHLIGHTS + [
        {"rank": 2, "kind": "ai_skip", "exercise_name": "Plank", "reason_en": "shoulder pain", "joint": None},
        {"rank": 3, "kind": "pain_no_change", "exercise_name": None, "joint": "hip"},
    ]
    assert note.fallback_note(highlights, "female").startswith("Hi ma!")
    assert note.fallback_note(highlights, "male").startswith("Hi pa!")
    assert note.fallback_note(highlights, None).startswith("Hi!")
    text = note.fallback_note(highlights, "female")
    assert "Box squat" in text and "Plank" in text
    assert len(text.split()) <= MAX_NOTE_WORDS
    assert "புது week" in note.fallback_note([{"kind": "quiet_week"}], None)
