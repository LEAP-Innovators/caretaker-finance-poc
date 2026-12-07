"""The receipt eval set runs with the tests: a change that alters any draft fails here."""
import copy

from app import llm
from app.receipts import reading
from evals import receipts_reading as run


def test_the_offline_eval_set_is_exact():
    lines = []
    assert run.main([], out=lines.append) == 0, "\n".join(lines)
    assert lines[-1].startswith("score 1.00")


def test_the_set_has_twelve_named_cases_each_with_a_reason():
    assert len(run.CASES) == 12
    assert len({case["name"] for case in run.CASES}) == 12
    assert all(case["why"] and case["expect"] and case["printed"] and case["answer"]["lines"] for case in run.CASES)
    # Both ways of picking are covered: by the words, and by the model with its picks checked.
    assert {case["expect"].get("by") for case in run.CASES} >= {"words", "model"}


def test_a_wrong_draft_is_a_miss_named_by_field(monkeypatch):
    real = reading.draft_fields

    def changed(result, vendors=None):
        draft = copy.deepcopy(real(result, vendors))
        draft["fields"]["total_cents"] = (draft["fields"]["total_cents"] or 0) + 1
        return draft

    monkeypatch.setattr(reading, "draft_fields", changed)
    lines = []
    assert run.main([], out=lines.append) == 1
    assert any(line.startswith("MISS cash, known vendor: total_cents") for line in lines)


def test_a_missing_or_extra_field_is_a_miss(monkeypatch):
    real = reading.draft_fields

    def extra(result, vendors=None):
        draft = real(result, vendors)
        draft["fields"]["guess"] = "x"
        return draft

    monkeypatch.setattr(reading, "draft_fields", extra)
    assert run.main([], out=[].append) == 1


def test_live_needs_the_reader_installed(monkeypatch):
    monkeypatch.setattr(reading, "reader_from_env", lambda: None)
    lines = []
    assert run.main(["--live"], out=lines.append) == 2
    assert "not installed" in lines[0]


def test_live_reads_each_drawn_photo_and_scores_it_field_by_field(monkeypatch):
    """Without a model the cases whose draft is the model's are skipped, and every other case is drawn, read on this
    machine and scored."""
    monkeypatch.setattr(llm, "on", lambda: False)

    class Reader:
        """Answers each photo with its case's stored lines (no picks), so the drawing and scoring path runs fast."""

        def __init__(self):
            self.answers = iter({**case["answer"], "picked": None} for case in run.CASES
                                if not case["answer"].get("picked"))

        def analyze(self, image, pick=True):
            assert image[:2] == b"\xff\xd8" and pick is False  # a JPEG photo was drawn; no model to pick
            return next(self.answers)

    monkeypatch.setattr(reading, "reader_from_env", Reader)
    lines = []
    assert run.main(["--live"], out=lines.append) == 0, "\n".join(lines)
    assert sum(line.startswith("skip ") for line in lines) == 3 and sum(line.startswith("ok ") for line in lines) == 9
    assert lines[-1] == "score 1.00 (65/65 fields) live (the words picked)"
