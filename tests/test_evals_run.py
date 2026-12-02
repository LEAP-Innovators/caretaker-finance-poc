"""The offline eval run passes with the tests, so a change that breaks a Must fails here first."""
from evals import run


def test_offline_evals_pass_every_must():
    lines = []
    assert run.main([], out=lines.append) == 0, "\n".join(lines)
    assert lines[-1] == "all Musts pass"
