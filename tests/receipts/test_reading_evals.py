"""The receipt eval set runs with the tests: a change that alters any draft fails here."""
import copy

from app.receipts import reading
from evals import receipts_reading as run


def test_the_offline_eval_set_is_exact():
    lines = []
    assert run.main([], out=lines.append) == 0, "\n".join(lines)
    assert lines[-1].startswith("score 1.00")


def test_the_set_has_ten_named_cases_each_with_a_reason():
    assert len(run.CASES) == 10
    assert len({case["name"] for case in run.CASES}) == 10
    assert all(case["why"] and case["expect"] for case in run.CASES)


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


def test_live_needs_the_reader_settings(monkeypatch):
    monkeypatch.delenv("AZURE_DI_ENDPOINT", raising=False)
    lines = []
    assert run.main(["--live"], out=lines.append) == 2
    assert "AZURE_DI_ENDPOINT" in lines[0]


def test_live_scores_a_reader_field_by_field():
    class Reader:
        """Answers each photo with its case's stored reading, so the drawing and scoring path runs offline."""

        def __init__(self):
            self.answers = iter(case["provider"] for case in run.CASES if case.get("printed"))

        def analyze(self, image):
            assert image[:2] == b"\xff\xd8"  # a JPEG photo was drawn
            return next(self.answers)

    reader = Reader()
    marks = [run.live(case, reader) for case in run.CASES if case.get("printed")]
    assert marks and all(all(right for _, right in case) for case in marks)
