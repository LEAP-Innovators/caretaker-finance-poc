"""Every text file in the repo is clean: no control character except tab, line feed and carriage return.

A shell heredoc can turn a backslash-b or backslash-n written in code into the real character, and the code then
quietly does something else. This test catches that.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTROL = re.compile(rb'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
TEXT = {'.py', '.sql', '.sh', '.md', '.toml', '.txt', '.json', '.yaml', '.yml', '.cfg', '.ini', '.lock'}
SKIPPED = {'__pycache__', '.venv', '.pytest_cache', 'node_modules'}


def test_no_source_file_holds_a_control_character():
    damaged = [f'{path.relative_to(ROOT).as_posix()}:{number}'
               for path in sorted(ROOT.rglob('*'))
               if path.is_file() and path.suffix in TEXT and not SKIPPED & set(path.parts)
               for number, line in enumerate(path.read_bytes().split(b'\n'), 1) if CONTROL.search(line)]
    assert damaged == []
