"""Local settings come from .env; a value already in the environment wins, and nothing is printed."""
import os

from app import env


def test_settings_load_from_the_file_without_replacing_what_is_set(tmp_path, monkeypatch, capsys):
    file = tmp_path / ".env"
    lines = ["# comment", 'AZURE_DI_ENDPOINT="https://reader.example"', "AZURE_DI_KEY=fake", "MODEL=", "BROKEN LINE"]
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Set through monkeypatch (empty counts as unset) so whatever load() writes is undone after the test.
    monkeypatch.setenv("AZURE_DI_ENDPOINT", "")
    monkeypatch.setenv("AZURE_DI_KEY", "from-shell")
    monkeypatch.setenv("MODEL", "")
    assert env.load(file) == ["AZURE_DI_ENDPOINT"]
    assert os.environ["AZURE_DI_ENDPOINT"] == "https://reader.example" and os.environ["AZURE_DI_KEY"] == "from-shell"
    assert os.environ["MODEL"] == ""
    assert capsys.readouterr().out == ""


def test_no_file_changes_nothing(tmp_path):
    assert env.load(tmp_path / "missing.env") == []
