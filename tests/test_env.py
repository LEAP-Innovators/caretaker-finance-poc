"""Local settings come from .env; a value already in the environment wins, and nothing is printed."""
import os

from app import env


def test_settings_load_from_the_file_without_replacing_what_is_set(tmp_path, monkeypatch, capsys):
    file = tmp_path / ".env"
    lines = ["# comment", 'SAMPLE_URL="https://reader.example"', "SAMPLE_KEY=fake", "MODEL=", "BROKEN LINE"]
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Set through monkeypatch (empty counts as unset) so whatever load() writes is undone after the test.
    monkeypatch.setenv("SAMPLE_URL", "")
    monkeypatch.setenv("SAMPLE_KEY", "from-shell")
    monkeypatch.setenv("MODEL", "")
    assert env.load(file) == ["SAMPLE_URL"]
    assert os.environ["SAMPLE_URL"] == "https://reader.example" and os.environ["SAMPLE_KEY"] == "from-shell"
    assert os.environ["MODEL"] == ""
    assert capsys.readouterr().out == ""


def test_no_file_changes_nothing(tmp_path):
    assert env.load(tmp_path / "missing.env") == []
