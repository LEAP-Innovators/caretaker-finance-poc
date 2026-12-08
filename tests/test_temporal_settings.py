"""Temporal on a shared server: the .env settings (TLS, API key, certificates) and the scope that keeps each machine's
work apart. No server needed."""
import asyncio

import pytest
from temporalio.service import TLSConfig

from app import temporal, worker

SETTINGS = ("TEMPORAL_ADDRESS", "TEMPORAL_NAMESPACE", "TEMPORAL_API_KEY", "TEMPORAL_TLS", "TEMPORAL_TLS_CA",
            "TEMPORAL_TLS_CERT", "TEMPORAL_TLS_KEY", "TEMPORAL_TLS_SERVER_NAME", "TEMPORAL_QUEUE_PREFIX",
            "TEMPORAL_MAKE_ENDPOINTS")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    temporal.forget()
    yield
    temporal.forget()


def test_this_machines_own_server_needs_no_tls_and_no_scope(monkeypatch):
    for address in ("localhost:7233", "127.0.0.1:7233", "[::1]:7233"):
        monkeypatch.setenv("TEMPORAL_ADDRESS", address)
        assert not temporal.shared() and temporal.scope() == "" and temporal.queue("receipts") == "receipts"
        assert temporal.connect_options() == {"namespace": "caretaker-poc"}


def test_a_shared_server_keeps_each_machine_apart(monkeypatch):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    made_up = temporal.scope()
    assert temporal.shared() and made_up.startswith("dev-") and len(made_up) == len("dev-123456-")
    assert temporal.scope() == made_up  # the same every run on this machine
    assert temporal.queue("receipts") == f"{made_up}receipts"
    assert temporal.endpoint("caretaker-receipts") == f"{made_up}caretaker-receipts"
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", "Pushkar")
    assert temporal.scope() == "pushkar-" and temporal.queue("flows") == "pushkar-flows"


@pytest.mark.parametrize("prefix", ["1abc", "push kar", "pushkar_", "a" * 40])
def test_a_prefix_that_cannot_name_a_queue_or_endpoint_is_refused(monkeypatch, prefix):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", prefix)
    with pytest.raises(temporal.Settings, match="TEMPORAL_QUEUE_PREFIX"):
        temporal.connect_options()


def test_an_api_key_turns_tls_on_and_never_goes_without_it(monkeypatch):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_NAMESPACE", "caretaker")
    monkeypatch.setenv("TEMPORAL_API_KEY", "a-key")
    assert temporal.connect_options() == {"namespace": "caretaker", "tls": True, "api_key": "a-key"}
    monkeypatch.setenv("TEMPORAL_TLS", "off")
    with pytest.raises(temporal.Settings) as refused:
        temporal.connect_options()
    assert "a-key" not in str(refused.value)  # a key's value is never in a message


def test_port_443_and_tls_on_mean_tls(monkeypatch):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:443")
    assert temporal.connect_options()["tls"] is True
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    assert "tls" not in temporal.connect_options()
    monkeypatch.setenv("TEMPORAL_TLS", "on")
    assert temporal.connect_options()["tls"] is True
    monkeypatch.setenv("TEMPORAL_TLS", "maybe")
    with pytest.raises(temporal.Settings, match="on or off"):
        temporal.connect_options()


def test_certificates_are_read_from_their_files(monkeypatch, tmp_path):
    (tmp_path / "ca.pem").write_bytes(b"CA")
    (tmp_path / "me.pem").write_bytes(b"CERT")
    (tmp_path / "me.key").write_bytes(b"KEY")
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_TLS_CA", str(tmp_path / "ca.pem"))
    monkeypatch.setenv("TEMPORAL_TLS_CERT", str(tmp_path / "me.pem"))
    monkeypatch.setenv("TEMPORAL_TLS_KEY", str(tmp_path / "me.key"))
    monkeypatch.setenv("TEMPORAL_TLS_SERVER_NAME", "temporal.internal")
    tls = temporal.connect_options()["tls"]
    assert isinstance(tls, TLSConfig)
    assert (tls.server_root_ca_cert, tls.client_cert, tls.client_private_key, tls.domain) == (
        b"CA", b"CERT", b"KEY", "temporal.internal")


def test_a_missing_certificate_file_or_half_a_pair_is_named(monkeypatch, tmp_path):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_TLS_CA", str(tmp_path / "nowhere.pem"))
    with pytest.raises(temporal.Settings, match="TEMPORAL_TLS_CA"):
        temporal.connect_options()
    monkeypatch.delenv("TEMPORAL_TLS_CA")
    (tmp_path / "me.pem").write_bytes(b"CERT")
    monkeypatch.setenv("TEMPORAL_TLS_CERT", str(tmp_path / "me.pem"))
    with pytest.raises(temporal.Settings, match="both or neither"):
        temporal.connect_options()


def test_a_bad_setting_makes_the_app_say_workflows_unavailable(monkeypatch):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_TLS", "maybe")
    with pytest.raises(temporal.Refused) as refused:
        asyncio.run(temporal.client())
    assert refused.value.reason == "workflows_unavailable"


class FakeHandle:
    async def result(self):
        return "done"


class FakeClient:
    def __init__(self):
        self.ids = []

    async def start_workflow(self, workflow, request, *, id, **options):  # noqa: A002 (the SDK's own name)
        self.ids.append(id)
        return FakeHandle()


def test_runs_on_a_shared_server_carry_this_machines_scope(monkeypatch):
    """Ids such as graph-sync-all, or a statement's id made from its contents, are the same on every laptop: without the
    scope one laptop would join another's run and get an answer from that laptop's database."""
    monkeypatch.setenv("TEMPORAL_ADDRESS", "temporal.example.org:7233")
    monkeypatch.setenv("TEMPORAL_QUEUE_PREFIX", "pushkar-")
    fake = FakeClient()
    monkeypatch.setattr(temporal, "_client", fake)
    assert asyncio.run(temporal.run(object(), None, workflow_id="chat-ch_1", task_queue="pushkar-summarizer")) == "done"
    assert asyncio.run(temporal.start(object(), None, workflow_id="graph-sync-all", task_queue="pushkar-flows"))
    assert fake.ids == ["pushkar-chat-ch_1", "pushkar-graph-sync-all"]


def test_a_run_already_going_counts_as_started_so_the_work_is_not_done_twice(monkeypatch):
    """After an app restart the seed's policies are started again while their runs from before still go on (Temporal
    retries a step the stopped app left). Reading them in the app as well would read each policy twice."""
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from app.safe import flow as safe_flow

    class Running(FakeClient):
        async def start_workflow(self, workflow, request, *, id, **options):  # noqa: A002 (the SDK's own name)
            self.ids.append(id)
            raise WorkflowAlreadyStartedError(id, "ReadPolicy")

    monkeypatch.setenv("TEMPORAL_ADDRESS", "localhost:7233")
    monkeypatch.setattr(temporal, "_client", Running())
    read_here = []
    monkeypatch.setattr(safe_flow.service, "ingest", read_here.append)
    assert asyncio.run(temporal.start(object(), None, workflow_id="read-policy-safe_1", task_queue="safe"))
    asyncio.run(safe_flow.read_later(["safe_1"]))
    asyncio.run(safe_flow.wait_for_reading())
    assert read_here == []


def test_the_worker_leaves_endpoints_to_the_servers_owner_when_told(monkeypatch):
    monkeypatch.setenv("TEMPORAL_ADDRESS", "localhost:7233")
    made = []

    async def ensure(name, task_queue):
        made.append((name, task_queue))

    monkeypatch.setattr(temporal, "ensure_endpoint", ensure)
    monkeypatch.setenv("TEMPORAL_MAKE_ENDPOINTS", "0")
    asyncio.run(worker.endpoints())
    assert made == []
    monkeypatch.delenv("TEMPORAL_MAKE_ENDPOINTS")
    asyncio.run(worker.endpoints())
    assert made == [("caretaker-receipts", "receipts")]
