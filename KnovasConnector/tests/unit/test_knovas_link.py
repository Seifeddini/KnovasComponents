"""The connector behind Knovas Link (SS-1702): everything it sends goes to Link, and the Platform's pause holds."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from platform_link import knovas_link
from platform_link.client import Refused
from platform_link.knovas_link import Jobs, LinkAgent, LinkClient, LinkOperations, read_original, source_ref
from sync import ingest_rate_limit, knovas_uploader, sync_scheduler
from sync.deletion_guard import HeldRemovals, Verdict
from sync.sync_executor import SyncRunResult

URL = "http://knovas-link:8460"
HOLD = Verdict(tracked=4, removals=2, share=0.5, max_share=0.2, min_remove=1, empty_sources=0, reasons=["share"])
RESULT_SCHEMA = Path(__file__).resolve().parents[3] / "KnovasLink/contracts/job-result.schema.json"


class Answer:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, {} if body is None else body
        self.content = json.dumps(self._body).encode()

    def json(self):
        return self._body


class FakeLink:
    """The requests session: what was called, and Link's answers by path."""

    def __init__(self, **answers):
        self.calls, self.answers = [], answers

    def request(self, method, url, **kw):
        path = url.removeprefix(URL + "/local/v1")
        self.calls.append((method, path, kw))
        return self.answers.get(path) or Answer()

    def sent(self, path):
        return [kw["json"] for _, p, kw in self.calls if p == path]


def _source(**more):
    return {"workspace": "w", "key": "onedrive", "kind": "knovas_connector", "access": "read", "fetch": True,
            "settings": {"folder": "", "access_groups": "alle"}, **more}


@pytest.fixture
def share(tmp_path, monkeypatch):
    root = tmp_path / "ablage"
    (root / "Akten").mkdir(parents=True)
    (root / "Akten" / "eins.md").write_text("Mietvertrag", encoding="utf-8")
    (tmp_path / "state").mkdir()
    token = tmp_path / "token"
    token.write_text("t0ken\n", encoding="ascii")
    for name in ("RC_PLATFORM_URL", "M365_FOLDER_URL", "SEMANTIX_CLIENT_CERT_PATH", "SEMANTIX_CLIENT_KEY_PATH",
                 "SEMANTIX_CA_CERT_PATH", "RC_CLIENT_ID", "RC_INSTANCE_TOKEN", "KNOVAS_INTERNAL_API_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RC_SYNC_STATE_PATH", str(tmp_path / "state" / ".rc-sync-state.json"))
    monkeypatch.setenv("SEARCH_CONTEXT_STORE_PATH", str(tmp_path / "ctx"))
    monkeypatch.setenv("RC_WATCH_ROOTS", str(root))
    monkeypatch.setenv("RC_SYNC_CONFIG_PATH", str(tmp_path / "state" / "sync_config.json"))
    monkeypatch.setenv("RC_LINK_URL", URL)
    monkeypatch.setenv("RC_LINK_TOKEN_FILE", str(token))
    monkeypatch.setenv("SEMANTIX_SECURE_BASE_URL", "https://brain.example:8443")
    monkeypatch.setenv("SEMANTIX_CERT_AUTO_RENEW_ENABLED", "true")
    from config import load_config, reset_config

    reset_config()
    load_config(validate=False, force_reload=True)
    yield root
    knovas_uploader.use_link(None, None)
    sync_scheduler.set_cycle_listener(None)
    reset_config()


def _client(**answers):
    return LinkClient(URL, "knovas-connector", "t0ken", session=FakeLink(**answers))


class TestStart:
    def test_it_needs_no_certificate_and_no_enrolment(self, share, monkeypatch):
        import os

        from config import _missing_required_env, load_config

        knovas_link.prepare(session=FakeLink())
        assert _missing_required_env() == []
        assert load_config(force_reload=True).semantix_secure_base_url == URL + "/local/v1/brain"
        assert os.environ["SEMANTIX_CERT_AUTO_RENEW_ENABLED"] == "false"

    def test_two_ways_at_once_are_refused(self, share, monkeypatch):
        monkeypatch.setenv("RC_PLATFORM_URL", "https://platform.example/api/connectors/v1")
        with pytest.raises(RuntimeError, match="not both"):
            knovas_link.prepare()

    def test_without_links_token_it_does_not_start(self, share, monkeypatch, tmp_path):
        monkeypatch.setenv("RC_LINK_TOKEN_FILE", str(tmp_path / "none"))
        with pytest.raises(RuntimeError, match="RC_LINK_TOKEN_FILE"):
            knovas_link.prepare()

    def test_it_registers_for_probes_and_fetches(self):
        client = _client()
        client.register()
        [body] = client.session.sent("/register")
        assert (body["component"], body["kind"], body["job_kinds"]) == ("knovas-connector", "knovas_connector", ["fetch", "probe"])
        assert "fetch:knovas_connector" in body["capabilities"]


class TestUpload:
    def _upload(self, share, sources):
        client = knovas_link.prepare(session=FakeLink(**{
            "/brain/secured/init_document_transmission": Answer(200, {"key": "k"})}))
        client.sources = sources
        ingest_rate_limit.configure(6000, 100)
        with patch("requests.request", side_effect=AssertionError("a call past Knovas Link")):
            done = knovas_uploader.SemantixUploader().upload_file(share / "Akten/eins.md", "Akten/eins.md", {})
        assert done.status == "ok", done.error
        return client

    def test_every_call_goes_to_link_with_its_token_and_no_certificate(self, share):
        client = self._upload(share, [])
        assert [p for _, p, _ in client.session.calls] == ["/brain/secured/init_document_transmission",
                                                          "/brain/secured/transmit_document_part"]
        for _, _, kw in client.session.calls:
            assert kw["headers"] == {"Authorization": "Bearer t0ken", "X-Component": "knovas-connector"}
            assert "cert" not in kw
        assert "source_ref" not in client.session.sent("/brain/secured/init_document_transmission")[0]

    def test_an_upload_names_the_source_of_its_original(self, share):
        import hashlib

        client = self._upload(share, [_source()])
        assert client.session.sent("/brain/secured/init_document_transmission")[0]["source_ref"] == {
            "source": "onedrive", "external_id": "Akten/eins.md", "version": hashlib.sha256(b"Mietvertrag").hexdigest()}

    def test_a_removal_goes_through_link(self, share):
        client = knovas_link.prepare(session=FakeLink())
        assert knovas_uploader.SemantixUploader().delete_by_pointer("rc-sync/a.md") == (True, None)
        assert [(m, p) for m, p, _ in client.session.calls] == [("DELETE", "/brain/secured/delete_information_object")]

    def test_the_nearest_source_folder_wins_and_others_have_none(self, share):
        inner = _source(key="akten", settings={"folder": "Akten"})
        assert source_ref([_source(), inner], share / "Akten/eins.md")["source"] == "akten"
        assert source_ref([_source(), inner], share / "Akten/eins.md")["external_id"] == "eins.md"
        assert source_ref([_source()], Path("/tmp/elsewhere.md")) is None


class TestFetch:
    def _answer(self, client, **args):
        client.sources, client.sources_at = [_source()], knovas_link.time.monotonic()
        out = Jobs(client).answer({"id": "j1", "kind": "fetch", "source": "onedrive",
                                   "args": {"external_id": "Akten/eins.md", "max_bytes": 1000, **args}})
        if out is not None:
            jsonschema = pytest.importorskip("jsonschema")
            schema = json.loads(RESULT_SCHEMA.read_text(encoding="utf-8"))
            jsonschema.Draft202012Validator(schema).validate({**out, "duration_ms": 1})
        return out

    def test_the_original_goes_in_parts_with_its_own_version(self, share, monkeypatch):
        monkeypatch.setattr(knovas_link, "PART_BYTES", 4)
        client = _client()
        out = self._answer(client, version="0" * 64)
        parts = [(kw["params"]["n"], kw["data"]) for _, p, kw in client.session.calls if p == "/jobs/j1/part"]
        assert parts == [("0", b"Miet"), ("1", b"vert"), ("2", b"rag")]
        assert out["status"] == "ok" and out["parts"] == 3 and out["bytes"] == 11
        assert out["version"] == out["bytes_sha256"] != "0" * 64

    def test_too_large_is_refused_without_a_part(self, share):
        client = _client()
        assert self._answer(client, max_bytes=5)["code"] == "too_large"
        assert client.session.calls == []

    def test_a_source_switched_off_hands_out_nothing(self, share):
        client = _client()
        client.sources, client.sources_at = [_source(fetch=False)], knovas_link.time.monotonic()
        out = Jobs(client).answer({"id": "j", "kind": "fetch", "source": "onedrive", "args": {}})
        assert (out["status"], out["code"]) == ("refused", "fetch_disabled")

    @pytest.mark.parametrize("name", ["../geheim.md", "/etc/passwd", "Akten/../../geheim.md", "Akten", "nichts.md", "",
                                      "a\x00b", "verweis.md", None])
    def test_nothing_outside_the_folder_is_read(self, share, name):
        (share.parent / "geheim.md").write_text("geheim", encoding="utf-8")
        (share / "verweis.md").symlink_to(share.parent / "geheim.md")
        assert read_original(_source(), name, 1000) == (None, "not_found")

    def test_a_part_link_takes_no_more_ends_the_job(self, share):
        assert self._answer(_client(**{"/jobs/j1/part": Answer(409, {"error": "ended"})})) is None

    def test_a_probe_is_answered(self):
        assert Jobs(_client()).answer({"id": "j", "kind": "probe"}) == {"status": "ok"}


class TestContinuousSync:
    @pytest.fixture
    def agent(self, share, tmp_path):
        client = _client(**{"/heartbeat": Answer(200, {"paused": False}), "/config": Answer(200, {"sources": []})})
        return LinkAgent(client, LinkOperations(tmp_path / "state"), background=False)

    def test_it_starts_with_the_first_heartbeat_and_follows_the_pause(self, agent):
        beats = agent.client.session.answers
        with patch.object(sync_scheduler, "maybe_auto_start") as start, \
                patch("platform_link.operations.stop_continuous") as stop, \
                patch.object(sync_scheduler, "worker_alive", return_value=False) as alive:
            start.side_effect = lambda: setattr(alive, "return_value", True)
            stop.side_effect = lambda: setattr(alive, "return_value", False)
            agent.tick()
            agent.tick()
            assert (start.call_count, stop.call_count) == (1, 0)
            beats["/heartbeat"] = Answer(200, {"paused": True})
            agent.tick()
            agent.tick()
            assert (start.call_count, stop.call_count) == (1, 1)
            beats["/heartbeat"] = Answer(200, {"paused": False})
            agent.tick()
            assert start.call_count == 2

    def test_a_pause_and_its_end_in_one_answer_leave_the_sync_running(self, agent):
        beats = agent.client.session.answers
        with patch.object(sync_scheduler, "maybe_auto_start") as start, \
                patch("platform_link.operations.stop_continuous") as stop, \
                patch.object(sync_scheduler, "worker_alive", return_value=False) as alive:
            start.side_effect = lambda: setattr(alive, "return_value", True)
            stop.side_effect = lambda: setattr(alive, "return_value", False)
            agent.tick()
            beats["/heartbeat"] = Answer(200, {"paused": False, "commands": [{"id": "1", "command": "pause"},
                                                                            {"id": "2", "command": "resume"}]})
            agent.tick()
            assert not alive.return_value
            beats["/heartbeat"] = Answer(200, {"paused": False})
            agent.tick()
            assert alive.return_value and start.call_count == 2

    def test_a_bad_sync_configuration_does_not_end_the_heartbeat(self, agent):
        with patch.object(sync_scheduler, "maybe_auto_start", side_effect=ValueError("mode")), \
                patch.object(sync_scheduler, "worker_alive", return_value=False):
            agent.tick()
            agent.tick()
        beats = agent.client.session.sent("/heartbeat")
        assert [b["state"] for b in beats] == ["online", "degraded"]

    def test_an_apply_beside_the_running_sync_wakes_it(self, agent):
        with patch.object(sync_scheduler, "worker_alive", return_value=True), \
                patch.object(sync_scheduler, "request_cycle_now") as wake:
            assert agent.operations.apply({}).status == "ok"
        assert wake.call_count == 1

    def test_a_dry_run_makes_its_folder(self, share, tmp_path):
        operations = LinkOperations(tmp_path / "state" / "platform-link")
        outcome = operations.dry_run({"sources": [_source()]})
        assert (outcome.status, outcome.added) == ("ok", 1) and operations.plan_path.is_file()

    def test_start_reports_the_continuous_cycles(self, tmp_path):
        with patch("platform_link.knovas_link.threading.Thread"):
            agent = knovas_link.start(_client(), tmp_path, 30)
        assert sync_scheduler._cycle_listener == agent.cycle
        sync_scheduler.set_cycle_listener(None)

    def test_a_connector_paused_before_it_started_sends_nothing(self, agent):
        agent.client.session.answers["/heartbeat"] = Answer(200, {"paused": True})
        with patch.object(sync_scheduler, "maybe_auto_start") as start, patch("platform_link.operations.stop_continuous"):
            agent.tick()
        assert start.call_count == 0

    def test_it_does_not_start_while_link_does_not_answer(self, agent):
        agent.client.session.answers["/heartbeat"] = Answer(503, {"error": "unreachable"})
        with patch.object(sync_scheduler, "maybe_auto_start") as start, pytest.raises(Refused):
            agent.tick()
        assert start.call_count == 0

    def test_only_a_cycle_with_news_is_reported_and_never_a_name(self, agent):
        now = dt.datetime.now(dt.timezone.utc)
        agent.cycle(now, SyncRunResult(files_scanned=9))
        bad = SyncRunResult(files_uploaded=2, files_removed=1, errors=[{"path": "Akten/eins.md", "error": "x"}])
        agent.cycle(now, bad)
        agent.cycle(now, SyncRunResult(errors=bad.errors))       # the same error again is no news
        agent.cycle(now, SyncRunResult())                        # gone: is
        first, second = agent.client.session.sent("/report/runs")
        assert (first["status"], first["added"], first["retired"], first["errors"]) == ("failed", 2, 1, 1)
        assert (second["status"], second["errors"]) == ("ok", 0)
        assert "eins.md" not in json.dumps([first, second])

    def test_held_removals_are_reported_once_and_approved_as_shown(self, agent):
        verdict = HOLD
        held = HeldRemovals()
        held.hold(["a", "b"], verdict)
        result = SyncRunResult(removals_held=held.status(), errors=[{"path": "", "error": "deletion guard"}])
        now = dt.datetime.now(dt.timezone.utc)
        agent.cycle(now, result)
        agent.cycle(now, result)
        [run] = agent.client.session.sent("/report/runs")
        assert (run["status"], run["errors"]) == ("held", 0)
        assert run["held"] == [{"mapping": "documents", "retire": {"document": 2}, "share": 0.5}]
        assert agent.operations.approve({}).status == "ok" and held.approved_for(["a", "b"])

    def test_a_held_set_that_changed_is_not_approved(self, agent):
        verdict = HOLD
        held = HeldRemovals()
        held.hold(["a", "b"], verdict)
        agent.cycle(dt.datetime.now(dt.timezone.utc), SyncRunResult(removals_held=held.status(), errors=[{}]))
        held.hold(["a", "c"], verdict)
        assert agent.operations.approve({}).codes == ["approve.set_changed"]
        assert not held.approved_for(["a", "c"])

    def test_the_saved_folder_list_stays_the_one_that_is_used(self, agent, share):
        from config import get_config
        from sync.default_sync_body import build_default_sync_body

        body = build_default_sync_body(get_config())
        body["sources"] = [{"path": str(share / "Akten"), "recursive": True, "access_groups": ["Management"]}]
        sync_scheduler.save_last_sync_body(body)
        found, why = agent.operations._body({"sources": [_source()]})
        assert why is None and found["sources"] == body["sources"]
