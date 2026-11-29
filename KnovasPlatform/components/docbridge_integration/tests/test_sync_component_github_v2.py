"""The GitHub connector of connector protocol 2.0 (draft; FEAT-2026-11-10-write-back C-3, BET-2026-11-write-back WB-12):
the connector kit's conformance suite against an in-process GitHub, and the direct and native_review paths one by one.

brain-runner's compile-write is replaced by a stand-in that turns each fact into the front-matter key of the same name
and refuses the computed fact ``updated``; the real compile-write is bound by the 1.x write tests. The repository and
everything in it are made up.
"""
from __future__ import annotations

import re
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
import requests

from fake_github_rest import REPO, FakeGitHub, blob_sha

SYNC_SRC = Path(__file__).resolve().parents[2] / "sync_component" / "src"
if str(SYNC_SRC) not in sys.path:
    sys.path.insert(0, str(SYNC_SRC))

from knovas_connector_kit.conformance import run  # noqa: E402
from knovas_connector_kit.conformance.suite import Brain  # noqa: E402
from sync_component import github_v2  # noqa: E402

SOURCE = {"workspace": "ws-1", "key": "handbook", "kind": "github", "access": "read_write", "fetch": True,
          "settings": {"repository": REPO, "ref": "main"}, "component": "sync-component"}
PAGE = "---\ntitle: {title}\nowner: {owner}\nstatus: open\nupdated: 2026-11-01\n---\n\n# {title}\n\nBody text.\n"


def fake_compile(source):
    def run_job(job):
        args = job["args"]
        if "updated" in args["facts"]:
            return "refused", "computed_attribute"
        return "ok", {"external_id": args["external_id"], "expected_version": args["expected_version"],
                      "edits": [{"path": "front_matter." + k, "value": v} for k, v in args["facts"].items()]}
    return run_job


class FlakySession(requests.Session):
    """A session whose next request fails with an error text that quotes the credential."""

    def __init__(self, secret: str):
        super().__init__()
        self.secret, self.fail_next = secret, False

    def request(self, *a, **kw):
        if self.fail_next:
            self.fail_next = False
            raise requests.ConnectionError(f"connection refused while using {self.secret}")
        return super().request(*a, **kw)


class GitHubHarness:
    source = "handbook"

    def __init__(self):
        self.credential = "canary-token-" + uuid.uuid4().hex[:12]
        self.gh = FakeGitHub(tokens={self.credential: "write"})
        self.seed = self.gh.commit({f"pages/{n}.md": PAGE.format(title=f"Page {n}", owner=f"person-{n}").encode()
                                    for n in "abcd"})
        self.server = self.gh.serve()
        self.session = FlakySession(self.credential)
        self.data_dir = Path(tempfile.mkdtemp(prefix="gh-v2-"))
        self.connector = github_v2.GitHubConnector(
            source=lambda key: dict(SOURCE) if key == SOURCE["key"] else None,
            credential=lambda s: self.credential, compile=fake_compile,
            facts=lambda: ["owner", "status", "updated"], data_dir=self.data_dir, session=self.session,
            api_base=self.server.url)

    def close(self):
        self.server.server.shutdown()

    def sample_steps(self):
        return [{"action": "set_front_matter", "target": "pages/a.md", "params": {"mapping": "pages", "owner": "person-7"}},
                {"action": "set_front_matter", "target": "pages/b.md", "params": {"mapping": "pages", "status": "closed"}}]

    def same_item_steps(self):
        return [{"action": "set_front_matter", "target": "pages/d.md", "params": {"mapping": "pages", "owner": "person-9"}},
                {"action": "set_front_matter", "target": "pages/d.md", "params": {"mapping": "pages", "status": "closed"}}]

    def computed_step(self):
        return {"action": "set_front_matter", "target": "pages/c.md",
                "params": {"mapping": "pages", "updated": "2026-11-11"}}

    def change_behind(self, target):
        data = self.gh.file_at("main", target)
        self.gh.commit({target: data.replace(b"Body text.", b"Body text, edited elsewhere.")})

    def delete_behind(self, target):
        self.gh.commit({target: None})

    def set_cut_listing(self, on):
        pass

    def writes(self, target):
        n, at = 0, self.gh.branches["main"]
        while at is not None and at != self.seed:
            c = self.gh.commits[at]
            if c["tree"].get(target) != self.gh.commits[c["parent"]]["tree"].get(target):
                n += 1
            at = c["parent"]
        return n

    def crash_after_next_write(self):
        self.gh.after_put = lambda path, branch: setattr(self.gh, "fail_next_read", True)

    def fail_next_call_with_secret(self):
        self.session.fail_next = True

    def alter_next_write(self):
        def trigger(path, branch):
            data = self.gh.file_at(branch, path)
            self.gh.commit({path: re.sub(rb"owner: (\S+)", rb"owner: \1-altered", data)}, branch=branch)
        self.gh.after_put = trigger

    def review(self, stage_ref, accept):
        self.gh.review(int(stage_ref.rsplit("/", 1)[1]), accept)


harnesses: list = []


def make_harness():
    h = GitHubHarness()
    harnesses.append(h)
    return h


@pytest.fixture(autouse=True)
def _close_servers():
    yield
    while harnesses:
        harnesses.pop().close()


def test_the_github_connector_passes_the_conformance_suite():
    report = run(make_harness)
    assert report["failed"] == {}
    assert report["passed"] == github_v2.CONFORMANCE_PASSED == github_v2.conformance_passed()
    assert report["not_applicable"] == ["replay_changes_nothing", "deletion_guard", "review_outcome"], (
        "reading stays 1.x's for now; native_review is not declared (SS-953 D5)")


def test_with_native_review_on_the_suite_also_passes_review_outcome(monkeypatch):
    """The parked native_review path stays whole for when the Brain asks for outcomes (WB-33)."""
    monkeypatch.setattr(github_v2, "NATIVE_REVIEW", True)
    report = run(make_harness)
    assert report["failed"] == {}
    assert report["passed"] == github_v2.conformance_passed() == github_v2.CONFORMANCE_PASSED + ["review_outcome"]


def test_the_declaration_is_generic_and_names_the_writable_facts():
    h = make_harness()
    d = h.connector.declaration()
    action = d["actions"][0]
    assert (d["source_kind"], action["name"], action["staging"], action["inverse"]) == (
        "github", "set_front_matter", ["direct"], None)
    assert "review_outcome" not in d["conformance"]["passed"]
    assert [p["name"] for p in action["params"]] == ["mapping", "owner", "status", "updated"]


def _preview_and_act(h, brain, step, staging="direct"):
    prev = h.connector.handle(brain.preview([step], staging))
    version = prev["preview"]["read_versions"][0]["version"]
    job = brain.act([step], [version], staging)
    return prev, job, h.connector.handle(job)


def test_a_direct_write_is_one_commit_on_the_branch_with_the_permit_and_no_pull_request():
    h = make_harness()
    brain = Brain(h.source)
    step = h.sample_steps()[0]
    prev, job, res = _preview_and_act(h, brain, step)
    assert prev["preview"]["exact"] and any(c["field"] is None and c["diff"] for c in prev["preview"]["changes"])
    receipt = res["receipts"][0]
    assert res["status"] == "ok" and receipt["outcome"] == "written" and receipt["differences"] == []
    head = h.gh.commits[h.gh.branches["main"]]
    assert "Knovas-Permit: " + receipt["permit_id"] in head["message"].splitlines()
    assert h.gh.pulls == [] and receipt["version_after"] == blob_sha(h.gh.file_at("main", "pages/a.md"))
    text = h.gh.file_at("main", "pages/a.md").decode()
    assert "owner: person-7" in text and "status: open" in text and "Body text." in text


def test_a_file_changed_after_the_preview_is_a_conflict_and_nothing_is_written():
    h = make_harness()
    brain = Brain(h.source)
    step = h.sample_steps()[0]
    prev = h.connector.handle(brain.preview([step]))
    h.change_behind(step["target"])
    res = h.connector.handle(brain.act([step], [prev["preview"]["read_versions"][0]["version"]]))
    assert (res["status"], res["code"]) == ("conflict", "version_changed")
    assert res["conflict"]["found_version"] == blob_sha(h.gh.file_at("main", "pages/a.md"))
    assert h.writes("pages/a.md") == 1, "only the other edit"


def test_native_review_is_not_offered_and_a_staged_write_is_refused():
    """SS-953 D5: only direct until the Brain asks for a staged change's outcome; nothing is staged or written."""
    h = make_harness()
    brain = Brain(h.source)
    step = h.sample_steps()[1]
    prev = h.connector.handle(brain.preview([step], "native_review"))
    res = h.connector.handle(brain.act([step], ["0" * 40], "native_review"))
    assert (prev["status"], prev["code"]) == ("refused", "staging_unsupported")
    assert (res["status"], res["code"]) == ("refused", "staging_unsupported")
    assert h.gh.pulls == [] and h.writes(step["target"]) == 0


def test_native_review_opens_a_pull_request_and_follows_its_outcome(monkeypatch):
    monkeypatch.setattr(github_v2, "NATIVE_REVIEW", True)      # parked until WB-33 (SS-953 D5)
    h = make_harness()
    brain = Brain(h.source)
    step = h.sample_steps()[1]
    _prev, job, res = _preview_and_act(h, brain, step, "native_review")
    ref = res["receipts"][0]["source_ref"]
    assert res["receipts"][0]["outcome"] == "staged" and ref == h.gh.pulls[0]["html_url"]
    pid = res["receipts"][0]["permit_id"]
    ask = lambda: h.connector.handle(brain.job("review_outcome", {"stage_ref": ref, "permit_ids": [pid]}))  # noqa: E731
    assert ask()["review"]["state"] == "pending"
    h.review(ref, True)
    accepted = ask()["review"]
    assert accepted["state"] == "accepted" and accepted["receipts"][0]["differences"] == []
    assert "status: closed" in h.gh.file_at("main", "pages/b.md").decode()


def test_two_steps_on_one_file_are_told_apart_by_their_step():
    """D-14 (v2.0 as amended 2026-11-10): each change of a preview, the diff included, names the step it belongs to;
    an act holds one step, so its receipt and its conflict name step 0."""
    h = make_harness()
    brain = Brain(h.source)
    owner, status = h.same_item_steps()
    prev = h.connector.handle(brain.preview([owner, status]))
    changes = prev["preview"]["changes"]
    assert prev["status"] == "ok" and prev["preview"]["read_versions"] == [
        {"target": "pages/d.md", "version": blob_sha(h.gh.file_at("main", "pages/d.md"))}]
    assert [(c["step"], c["field"]) for c in changes] == [(0, "owner"), (0, None), (1, "status"), (1, None)]
    _prev, _job, res = _preview_and_act(h, brain, status)
    assert {v["step"] for v in res["receipts"][0]["values"]} == {0}
    h.change_behind("pages/d.md")
    stale = brain.act([owner], [prev["preview"]["read_versions"][0]["version"]])
    assert h.connector.handle(stale)["conflict"]["step"] == 0


def _written(h, brain):
    step = h.sample_steps()[0]
    _prev, job, res = _preview_and_act(h, brain, step)
    assert res["status"] == "ok" and res["receipts"][0]["outcome"] == "written"
    return step, job, res["receipts"][0]


def test_a_repeat_answers_the_receipt_read_at_the_commit_of_its_permit():
    """Verifier, Phase A, L4: the result of a write was lost and someone else changed the file since; the repeat's
    receipt is what the Knovas write left (read at the commit that carries the permit), not the branch's head."""
    h = make_harness()
    brain = Brain(h.source)
    step, job, first = _written(h, brain)
    knovas_blob = blob_sha(h.gh.file_at("main", "pages/a.md"))
    data = h.gh.file_at("main", "pages/a.md")
    h.gh.commit({"pages/a.md": data.replace(b"owner: person-7", b"owner: someone-else")})
    head = h.gh.branches["main"]
    again = h.connector.handle(job)
    receipt = again["receipts"][0]
    assert again["status"] == "ok" and h.gh.branches["main"] == head, "nothing written again"
    assert receipt["values"] == first["values"] and receipt["differences"] == []
    assert receipt["version_after"] == knovas_blob != blob_sha(h.gh.file_at("main", "pages/a.md"))
    reread = h.connector.handle(brain.job("reread", {"targets": ["pages/a.md"], "permit_ids": [first["permit_id"]]}))
    assert reread["receipts"][0]["version_after"] == knovas_blob
    assert reread["read"][0]["values"]["owner"] == "someone-else"


def test_a_repeat_finds_its_commit_behind_more_than_fifty_later_commits():
    """Before L4's fix only the last 50 commits on the file were searched: the repeat then wrote again (here: a
    conflict, the file having moved)."""
    h = make_harness()
    brain = Brain(h.source)
    step, job, first = _written(h, brain)
    for n in range(60):
        data = h.gh.file_at("main", "pages/a.md")
        h.gh.commit({"pages/a.md": data.replace(b"Body text", b"Body text " + str(n).encode(), 1)})
    head = h.gh.branches["main"]
    again = h.connector.handle(job)
    assert again["status"] == "ok" and again["receipts"][0]["values"] == first["values"]
    assert h.gh.branches["main"] == head


def test_a_history_longer_than_the_search_fails_explicitly_and_writes_nothing(monkeypatch, caplog):
    monkeypatch.setattr(github_v2, "COMMITS_PER_PAGE", 2)
    monkeypatch.setattr(github_v2, "MAX_COMMIT_PAGES", 2)
    h = make_harness()
    brain = Brain(h.source)
    step, job, first = _written(h, brain)
    for n in range(5):
        data = h.gh.file_at("main", "pages/a.md")
        h.gh.commit({"pages/a.md": data.replace(b"Body text", b"Body text " + str(n).encode(), 1)})
    head = h.gh.branches["main"]
    with caplog.at_level("WARNING", logger="sync_component.github_v2"):
        again = h.connector.handle(job)
    assert (again["status"], again["code"]) == ("failed", "internal")
    assert any("marker_search_incomplete" in r.getMessage() for r in caplog.records)
    assert h.gh.branches["main"] == head


def test_unstage_is_not_offered_in_v1():
    h = make_harness()
    res = h.connector.handle(Brain(h.source).job("unstage", {"stage_ref": "x", "permit_ids": [str(uuid.uuid4())]}))
    assert res["status"] == "unsupported"


def test_a_source_that_only_reads_is_never_written():
    h = make_harness()
    brain = Brain(h.source)
    step = h.sample_steps()[0]
    prev = h.connector.handle(brain.preview([step]))
    h.connector._source = lambda key: dict(SOURCE, access="read")
    res = h.connector.handle(brain.act([step], [prev["preview"]["read_versions"][0]["version"]]))
    assert (res["status"], res["code"]) == ("refused", "write_disabled") and h.writes("pages/a.md") == 0


def test_the_component_runs_on_the_one_connector_kit():
    """No copy of the kit beside the component: its image installs KnovasConnectorKit (built from the repository's
    root, test_sync_component_image.py), and these tests import the kit from there (pyproject.toml's pythonpath). The
    Platform's own image does not install the kit, so the Platform's code never imports it."""
    import knovas_connector_kit

    kit = Path(__file__).resolve().parents[4] / "KnovasConnectorKit" / "src"
    assert not [p for p in (SYNC_SRC / "knovas_connector_kit").rglob("*") if p.suffix in (".py", ".json", ".lock")]
    assert Path(knovas_connector_kit.__file__).resolve().is_relative_to(kit.resolve())
    platform_src = Path(__file__).resolve().parents[1] / "src"
    importers = [p.relative_to(platform_src).as_posix() for p in platform_src.rglob("*.py")
                 if re.search(r"^\s*(from|import)\s+knovas_connector_kit\b",
                              p.read_text(encoding="utf-8", errors="replace"), re.M)]
    assert importers == []


def test_sync_protocol_v2_adds_the_write_path_and_keeps_reading_fetch_and_the_1x_jobs(tmp_path):
    """C-5, the site's half (FEAT-2026-11-10-write-back; BET-2026-11-write-back WB-12): SYNC_PROTOCOL_V2=1 at the site
    adds the GitHub connector's declaration and the v2 job kinds to the component's registration and keeps everything
    it registered before: its reading capabilities (dry runs, applies, «bei neuen Commits»), fetch and the 1.x write
    jobs. The declaration names no stream (C-Q3): reading stays protocol 1.x's. Without the switch, nothing of v2."""
    from sync_component import __main__ as main_module
    from sync_component.agent import CAPABILITIES
    from sync_component.jobs import JOB_CAPABILITIES, JOB_KINDS, V2_JOB_KINDS, JobWorker

    assert all(main_module.protocol_v2({"SYNC_PROTOCOL_V2": v}) for v in ("1", "true", " TRUE ", "yes", "on"))
    assert not any(main_module.protocol_v2(env) for env in ({}, {"SYNC_PROTOCOL_V2": "0"}, {"SYNC_PROTOCOL_V2": "no"}))

    class Client:
        def __init__(self):
            self.registered = []

        def register(self, capabilities, job_kinds, declaration=None):
            self.registered.append((list(capabilities), list(job_kinds), declaration))
            return []

        def package(self):
            return {"workspaces": []}

    for on in (False, True):
        client = Client()
        worker = JobWorker(client, None, protocol_v2=on, data_dir=tmp_path / str(on))
        try:
            assert main_module.register(client, once=True,
                                        declaration=worker.v2.declaration if worker.v2 is not None else None)
        finally:
            worker.close()
        [(capabilities, job_kinds, declaration)] = client.registered
        assert capabilities == CAPABILITIES + JOB_CAPABILITIES
        assert {"dry_run", "apply", "poll_commits", "fetch:github", "write:github"} <= set(capabilities)
        assert job_kinds == JOB_KINDS + (V2_JOB_KINDS if on else [])
        assert (declaration is not None) is on
        if on:
            assert declaration["source_kind"] == "github" and declaration["streams"] == []
