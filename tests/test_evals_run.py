"""The offline eval run passes with the tests, so a change that breaks a Must fails here first."""
from evals import run


def test_offline_evals_pass_every_must():
    lines = []
    assert run.main([], out=lines.append) == 0, "\n".join(lines)
    assert lines[-1] == "all Musts pass"


def test_the_key_scan_fires_on_keys_and_not_on_settings():
    # Samples are built from parts so this file never holds one whole.
    value = "hunter" + "2hunter2"
    caught = [f"POSTGRES_PASSWORD: {value}", f"LITELLM_KEY={value}", f"UPSTREAM_API_KEY = {value}",
              f"LANGFUSE_INIT_PROJECT_SECRET_KEY: {value}", "sk-" + "a1b2c3d4" * 3, "0f" * 16,
              "UPSTREAM_API_KEY: " + "live-" + value]  # hyphens do not make a key a name: this one has digits
    fine = ["POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?run scripts.local_env}", "LITELLM_KEY=", "UPSTREAM_API_KEY=",
            "api_key: no-key-needed", 'LANGFUSE_SECRET_KEY"]', "MODEL=poc-model",
            # deploy/values: the env var's value is the name of a Key Vault secret, not the secret
            "  UPSTREAM_API_KEY: " + "caretaker-upstream-api-key",
            "  DEMO_SESSION_SECRET: " + "caretaker-demo-session-secret\n",
            "  LANGFUSE_SECRET_KEY: " + "caretaker-langfuse-secret-key"]
    assert all(run.SECRET.search(line) for line in caught), [l for l in caught if not run.SECRET.search(l)]
    assert not any(run.SECRET.search(line) for line in fine), [l for l in fine if run.SECRET.search(l)]
