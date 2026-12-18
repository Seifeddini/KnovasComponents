"""SYNC_PACKAGE_FROM_BRAIN (SS-1717, DEC-0111): the sync component takes its mappings and the configuration they need
from the Brain (brain-runner's `package pull` through Link's relay), not from a Builder workspace (Link's /package).

The runner and Link's local API stand in: ``PullRunner`` answers `package pull`, `plan`, `affected` and `apply` as
brain-runner's command line does; ``LinkStandIn`` gives the configuration and records the reports.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SYNC_SRC = Path(__file__).resolve().parents[2] / "sync_component" / "src"
sys.path.insert(0, str(SYNC_SRC))

from sync_component import __main__ as start  # noqa: E402
from sync_component.agent import Agent  # noqa: E402
from sync_component.engine import BRAIN_PACKAGE_DIR, PACKAGE_FILE, RunnerEngine  # noqa: E402
from sync_component.fetchers import Head, Reading  # noqa: E402

RELAY = {"BRAIN_API_URL": "http://knovas-link:8460/local/v1/brain", "BRAIN_LOCAL_TOKEN": "local-token"}
HASH_A, HASH_B = "a" * 64, "b" * 64
HEAD_1, HEAD_2 = "1" * 40, "2" * 40
SOURCE = {"workspace": "ws-1", "key": "knowledge-base", "kind": "github", "access": "read",
          "settings": {"repository": "acme/handbook", "ref": "main"}}
OTHER = {"workspace": "ws-1", "key": "jira-ss", "kind": "github", "access": "read",
         "settings": {"repository": "acme/other", "ref": "main"}}


class PullRunner:
    """brain-runner's command line for the calls the component makes."""

    def __init__(self):
        self.calls, self.envs = [], []
        self.pull_hash, self.pull_ok, self.pull_stdout = HASH_A, True, None
        self.mappings = [{"id": "decision-records", "source": "knowledge-base", "path": "mappings/decision-records.yaml"},
                         {"id": "jira-issues", "source": "jira-ss", "path": "mappings/jira-issues.yaml"},
                         {"id": "runbook-records", "source": "knowledge-base", "path": "mappings/runbook-records.yaml"}]
        self.affected = None

    def __call__(self, argv, **kw):
        args = argv[3:]
        self.calls.append(args)
        self.envs.append(kw["env"])
        if args[:2] == ["package", "pull"]:
            if not self.pull_ok:
                return SimpleNamespace(returncode=1, stdout="", stderr="the Brain did not answer")
            out = Path(args[args.index("--out") + 1])
            (out / "mappings").mkdir(parents=True, exist_ok=True)
            (out / PACKAGE_FILE).write_text("company: {key: ACME}\n", encoding="utf-8")
            for m in self.mappings:
                (out / m["path"]).write_text(f"id: {m['id']}\n", encoding="utf-8")
            stdout = self.pull_stdout if self.pull_stdout is not None else json.dumps(
                {"hash": self.pull_hash, "files": 1 + len(self.mappings), "mappings": self.mappings,
                 "manifest": PACKAGE_FILE})
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        if args[0] == "plan":
            mappings = [args[i + 1] for i, a in enumerate(args) if a == "--mapping"]
            plan = {"summary": {m: {"add": 1, "change": 0, "retire": 0} for m in mappings}, "blocked": [],
                    "source": {"commit": HEAD_1}}
            Path(args[args.index("--out") + 1]).write_text(json.dumps(plan), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[0] == "affected":
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.affected), stderr="")
        if args[0] == "apply":
            return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
                {"writes": 1, "errors": 0, "done": {"m.added": 1}, "blocked": []}))
        raise AssertionError(f"unexpected runner call {args}")

    def of(self, verb):
        return [c for c in self.calls if c[0] == verb or c[:2] == ["package", verb]]


class LinkStandIn:
    """Link's local API as the agent uses it: configuration, package, reports."""

    def __init__(self, sources, *, workspace_files=None):
        self.sources = sources
        self.workspace_files = workspace_files or {}
        self.package_asked = 0
        self.runs = []

    def config(self):
        return {"sources": self.sources,
                "mappings": [{"id": "old-mapping", "workspace": "ws-1", "source": s["key"]} for s in self.sources]}

    def package(self):
        self.package_asked += 1
        return {"workspaces": [{"workspace": "ws-1", "files": self.workspace_files}]}

    def report_run(self, **kw):
        self.runs.append(kw)

    def events(self, items):  # noqa: F811 - the agent calls client.events(list)
        self.events_seen = getattr(self, "events_seen", []) + list(items)

    def heartbeat(self, **kw):
        return {"schedule": {"mode": "commits", "poll_seconds": 15}, "commands": []}


def _fetch(settings, credential, root):
    return Reading(args=["--source", "github", "--repo", settings["repository"], "--ref", settings["ref"]])


def _world(tmp_path, *, from_brain=True, sources=(SOURCE,), heads=None):
    runner = PullRunner()
    engine = RunnerEngine(tmp_path / "sources", RELAY, run=runner, package_from_brain=from_brain)
    link = LinkStandIn([dict(s) for s in sources],
                       workspace_files={PACKAGE_FILE: "Y29tcGFueToge2tleTogT0xEfQo=",
                                        "mappings/old-mapping.yaml": "aWQ6IG9sZC1tYXBwaW5nCg=="})
    clock = {"now": dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)}
    agent = Agent(link, engine, fetchers={"github": _fetch}, checks={}, environ={},
                  now=lambda: clock["now"], heads=heads or {})
    return SimpleNamespace(runner=runner, engine=engine, link=link, agent=agent, clock=clock,
                           root=engine.source_root(SOURCE["workspace"], SOURCE["key"]))


def _codes(w):
    return [e["code"] for e in getattr(w.link, "events_seen", [])]


class TestTheSwitch:
    @pytest.mark.parametrize("value, on", [("true", True), ("1", True), ("on", True), ("", False), ("false", False)])
    def test_the_site_turns_it_on_with_one_line(self, value, on):
        assert start.package_from_brain({"SYNC_PACKAGE_FROM_BRAIN": value}) is on
        assert start.package_from_brain({}) is False

    def test_off_the_workspace_package_runs_as_before_and_no_pull_happens(self, tmp_path):
        w = _world(tmp_path, from_brain=False)
        w.agent.run("dry_run")
        assert w.runner.of("pull") == [] and w.link.package_asked == 1
        plan = w.runner.of("plan")[0]
        assert plan[plan.index("--config") + 1] == str(w.root / PACKAGE_FILE)
        assert plan[plan.index("--mapping") + 1] == "old-mapping"


class TestFromTheBrain:
    def test_a_dry_run_pulls_through_links_relay_and_plans_only_its_sources_mappings(self, tmp_path):
        w = _world(tmp_path)
        result = w.agent.run("dry_run")
        assert (result.status, result.added) == ("ok", 2)
        pull = w.runner.of("pull")
        assert len(pull) == 1 and pull[0][pull[0].index("--out") + 1] == str(w.root / BRAIN_PACKAGE_DIR)
        assert w.runner.envs[0]["BRAIN_API_URL"] == RELAY["BRAIN_API_URL"]
        assert w.runner.envs[0]["BRAIN_LOCAL_TOKEN"] == RELAY["BRAIN_LOCAL_TOKEN"]
        plan = w.runner.of("plan")[0]
        assert plan[plan.index("--config") + 1] == str(w.root / BRAIN_PACKAGE_DIR / PACKAGE_FILE)
        assert [plan[i + 1] for i, a in enumerate(plan) if a == "--mapping"] == ["decision-records", "runbook-records"]
        assert w.link.package_asked == 0                  # the workspace package is never asked for

    def test_a_workspace_packages_files_are_never_read_with_the_brains(self, tmp_path):
        w = _world(tmp_path, from_brain=False)
        w.agent.run("dry_run")                            # a workspace package lies beside the plan
        assert (w.root / "mappings" / "old-mapping.yaml").exists()
        w.engine.package_from_brain = True
        w.agent.run("dry_run")
        assert not (w.root / BRAIN_PACKAGE_DIR / "mappings" / "old-mapping.yaml").exists()
        plan = w.runner.of("plan")[-1]
        assert plan[plan.index("--config") + 1].startswith(str(w.root / BRAIN_PACKAGE_DIR))

    def test_the_plan_records_the_pulls_hash_as_its_package(self, tmp_path):
        w = _world(tmp_path)
        w.agent.run("dry_run")
        assert w.engine.pending(w.root)["package"] == HASH_A

    def test_an_apply_runs_the_plan_on_disk_and_pulls_nothing(self, tmp_path):
        w = _world(tmp_path)
        w.agent.run("dry_run")
        result = w.agent.run("apply")
        assert result.status == "ok" and len(w.runner.of("pull")) == 1
        assert w.engine.sync_state(w.root)["package"] == HASH_A

    def test_a_source_the_package_holds_no_mapping_for_plans_nothing(self, tmp_path):
        w = _world(tmp_path)
        w.runner.mappings = [m for m in w.runner.mappings if m["source"] != "knowledge-base"]
        result = w.agent.run("dry_run")
        assert w.runner.of("plan") == [] and "package.no_mapping_for_source" in result.codes


class TestAFailedPull:
    @pytest.mark.parametrize("breaks", ["exit", "not_json", "bad_hash", "no_mappings", "no_manifest"])
    def test_fails_the_run_and_plans_nothing(self, tmp_path, breaks):
        w = _world(tmp_path)
        if breaks == "exit":
            w.runner.pull_ok = False
        elif breaks == "not_json":
            w.runner.pull_stdout = "pulled 12 files"
        elif breaks == "bad_hash":
            w.runner.pull_hash = "not-a-hash"
        elif breaks == "no_mappings":
            w.runner.pull_stdout = json.dumps({"hash": HASH_A, "files": 1, "manifest": PACKAGE_FILE})
        else:
            w.runner.pull_stdout = json.dumps({"hash": HASH_A, "files": 1, "mappings": [], "manifest": "other.yaml"})
        result = w.agent.run("dry_run")
        assert result.status == "failed" and "package.pull_failed" in result.codes
        assert w.runner.of("plan") == []
        assert w.link.runs[-1]["status"] == "failed" and "package.pull_failed" in _codes(w)

    def test_after_a_good_pull_a_failed_one_never_runs_the_older_package(self, tmp_path):
        w = _world(tmp_path)
        w.agent.run("dry_run")
        w.runner.pull_ok = False
        result = w.agent.run("dry_run")
        assert result.status == "failed" and len(w.runner.of("plan")) == 1
        assert w.engine.pulled(w.root) is None


class TestOnNewCommits:
    def _heads(self, commit):
        return {"github": lambda settings, credential, etag=None: Head(commit=commit["sha"], etag=None)}

    def test_the_poll_plans_a_source_link_names_no_mapping_for_and_then_only_what_the_commits_concern(self, tmp_path):
        commit = {"sha": HEAD_1}
        w = _world(tmp_path, heads=self._heads(commit))
        w.link.config = lambda: {"sources": [dict(SOURCE)], "mappings": []}    # Link knows no mapping any more
        assert w.agent.poll({"mode": "commits"}) == [("ws-1", "knowledge-base")]
        w.agent.run("apply")
        commit["sha"] = HEAD_2
        w.runner.affected = {"head": HEAD_2, "mappings": ["runbook-records"]}
        w.clock["now"] += dt.timedelta(minutes=1)
        assert w.agent.poll({"mode": "commits"}) == [("ws-1", "knowledge-base")]
        plan = w.runner.of("plan")[-1]
        assert [plan[i + 1] for i, a in enumerate(plan) if a == "--mapping"] == ["runbook-records"]
        assert w.runner.of("affected")[-1][2].startswith(str(w.root / BRAIN_PACKAGE_DIR))

    def test_a_changed_package_plans_every_mapping_of_the_source(self, tmp_path):
        commit = {"sha": HEAD_1}
        w = _world(tmp_path, heads=self._heads(commit))
        w.agent.poll({"mode": "commits"})
        w.agent.run("apply")
        commit["sha"], w.runner.pull_hash = HEAD_2, HASH_B
        w.runner.affected = {"head": HEAD_2, "mappings": ["runbook-records"]}
        w.clock["now"] += dt.timedelta(minutes=1)
        w.agent.poll({"mode": "commits"})
        plan = w.runner.of("plan")[-1]
        assert [plan[i + 1] for i, a in enumerate(plan) if a == "--mapping"] == ["decision-records", "runbook-records"]
        assert w.runner.of("affected") == []
