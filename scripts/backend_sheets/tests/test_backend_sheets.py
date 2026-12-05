"""backend_sheets.py (SS-959) against a made-up repository and made-up sheets: every check fires on its own mismatch,
the clean case has none, and the rendered pages are kept and found stale. Nothing here names a real source."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backend_sheets as bs  # noqa: E402

REGISTRY = '''
def read_a(): pass
def read_b(): pass
def fetch_b(): pass
def write_b(): pass
READERS: dict = {"alpha": read_a, "beta": read_b}
HANDLERS = {("fetch", "beta"): fetch_b, ("write", "beta"): write_b}
'''

DECLARATION = {"protocol": "2.0", "connector": {"name": "gamma", "version": "0.1.0"}, "source_kind": "gamma",
               "streams": ["record", "state"], "fetch": False,
               "actions": [{"name": "set_x", "target_kind": "item", "params": [{"name": "x", "kind": "string",
                                                                                  "required": True}],
                            "preview": "exact", "staging": ["direct"], "grouping": "item", "inverse": None}],
               "conformance": {"suite": "2.0.0", "passed": ["p1", "p2"], "report_sha256": "aa"}}
REPORT = {"connector": {"name": "gamma", "version": "0.1.0", "package_sha256": "bb"}, "failed": {},
          "not_applicable": ["p3"], "passed": ["p2", "p1"], "report_sha256": "aa", "source_kind": "gamma",
          "suite": "2.0.0"}

SETTINGS = {"settings": 1, "repository": "the-repo",
            "connectors": {"gamma": {"declaration": "gamma/declaration.json", "conformance": "gamma/report.json"}},
            "registries": [{"file": "sync/kinds.py", "name": "READERS", "means": "read"},
                           {"file": "sync/kinds.py", "name": "HANDLERS", "means": {"fetch": "fetch", "write": "write"}}],
            "cards": "docs/components",
            "external": {"components": ["L2-ELSEWHERE"], "switches": ["FAR_SWITCH"], "paths": ["far/away.sh"]}}


def sheet(sid, kind, paths, status="live", **extra):
    out = {"sheet": 1, "id": sid, "name": sid, "source_kind": kind, "status": status, "owner": "PERS-x",
           "issues": [], "paths": paths, "reading": {"streams": "generated", "scope": "one thing"},
           "fetch": "generated", "writing": "generated", "access": {"credential": "a token"}, "proof": "generated",
           "brain": "generated", "setup": ["Start it (sync/kinds.py)."], "gaps": [{"issue": "X-1", "says": "slow"}],
           "approval": {"state": "draft"}}
    out.update(extra)
    return out


def clean_sheets():
    return {
        "BKD-alpha": sheet("BKD-alpha", "alpha", [{"component": "L3-SYNC", "protocol": "1.2", "does": ["read"]}]),
        "BKD-beta": sheet("BKD-beta", "beta", [{"component": "L3-SYNC", "protocol": "1.2", "does": ["read", "fetch",
                                                                                                    "write"],
                                                "switch": ["SYNC_SWITCH"]}]),
        "BKD-gamma": sheet("BKD-gamma", "gamma",
                           [{"component": "L3-GAMMA", "protocol": "2.0", "does": ["write"], "switch": ["FAR_SWITCH"]},
                            {"component": "L2-ELSEWHERE", "protocol": "none", "does": ["read"]}],
                           access={"credential": "a token", "permissions": {"read": "r", "write_direct": "w"}}),
        "BKD-delta": sheet("BKD-delta", None, [], status="planned"),
    }


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "sync").mkdir(parents=True)
    (root / "sync" / "kinds.py").write_text(REGISTRY + 'SWITCH = "SYNC_SWITCH"\n', encoding="utf-8")
    (root / "gamma").mkdir()
    (root / "gamma" / "declaration.json").write_text(json.dumps(DECLARATION), encoding="utf-8")
    (root / "gamma" / "report.json").write_text(json.dumps(REPORT), encoding="utf-8")
    (root / "docs" / "components").mkdir(parents=True)
    for card in ("L3-sync", "L3-gamma"):
        (root / "docs" / "components" / f"{card}.card.yaml").write_text("card: 2\n", encoding="utf-8")
    (root / "docs" / "notes.md").write_text("ONLY_IN_A_PAGE\n", encoding="utf-8")
    return root


def run(repo, sheets, settings=None):
    settings = settings or SETTINGS
    code = bs.read_code(repo, settings)
    return bs.check(sheets, code, settings, repo)


def codes(problems):
    return sorted({p.code for p in problems})


def test_the_clean_case_has_no_problem(repo):
    assert run(repo, clean_sheets()) == []


def test_a_deliberate_mismatch_is_caught_a_sheet_claims_a_fetch_the_declaration_does_not_offer(repo):
    sheets = clean_sheets()
    sheets["BKD-gamma"]["paths"][0]["does"] = ["fetch", "write"]
    problems = run(repo, sheets)
    assert [(p.code, p.sheet) for p in problems] == [("does_not_offered", "BKD-gamma")]


def test_the_code_offers_more_than_the_sheet_says(repo):
    sheets = clean_sheets()
    sheets["BKD-beta"]["paths"][0]["does"] = ["read"]
    assert codes(run(repo, sheets)) == ["does_not_claimed"]


def test_a_kind_the_code_serves_without_a_sheet(repo):
    sheets = clean_sheets()
    del sheets["BKD-alpha"]
    assert codes(run(repo, sheets)) == ["kind_without_sheet"]


def test_a_sheet_whose_kind_no_code_serves_fails_unless_planned(repo):
    sheets = clean_sheets()
    sheets["BKD-delta"]["source_kind"] = "delta"
    assert run(repo, sheets) == []
    sheets["BKD-delta"]["status"] = "partly"
    assert codes(run(repo, sheets)) == ["kind_without_code"]


def test_a_sheet_without_kind_may_only_have_paths_outside_the_protocol(repo):
    sheets = clean_sheets()
    sheets["BKD-delta"].update(status="partly", paths=[{"component": "L3-SYNC", "protocol": "none", "does": []}])
    assert run(repo, sheets) == []
    sheets["BKD-delta"]["paths"][0]["protocol"] = "1.2"
    assert codes(run(repo, sheets)) == ["kind_missing"]


def test_two_sheets_for_one_kind(repo):
    sheets = clean_sheets()
    sheets["BKD-alpha2"] = copy.deepcopy(sheets["BKD-alpha"]) | {"id": "BKD-alpha2"}
    assert codes(run(repo, sheets)) == ["kind_twice"]


def test_protocol_2_needs_a_declaration_and_a_declaration_needs_a_2_0_path(repo):
    sheets = clean_sheets()
    sheets["BKD-alpha"]["paths"][0]["protocol"] = "2.0"
    assert codes(run(repo, sheets)) == ["declaration_missing"]
    sheets = clean_sheets()
    sheets["BKD-gamma"]["paths"][0]["protocol"] = "1.2"
    assert codes(run(repo, sheets)) == ["protocol_not_claimed"]


@pytest.mark.parametrize("change, code", [
    (lambda r: r.update(failed={"p4": "boom"}), "report_failed"),
    (lambda r: r.update(passed=["p1"]), "report_passed"),
    (lambda r: r.update(report_sha256="cc"), "report_hash"),
    (lambda r: r.update(source_kind="other"), "report_kind"),
])
def test_the_declaration_and_its_conformance_report_must_agree(repo, change, code):
    report = copy.deepcopy(REPORT)
    change(report)
    (repo / "gamma" / "report.json").write_text(json.dumps(report), encoding="utf-8")
    assert code in codes(run(repo, clean_sheets()))


def test_a_declaration_for_another_kind(repo):
    decl = copy.deepcopy(DECLARATION) | {"source_kind": "other"}
    (repo / "gamma" / "declaration.json").write_text(json.dumps(decl), encoding="utf-8")
    assert "declaration_kind" in codes(run(repo, clean_sheets()))


def test_write_permissions_per_staging_must_match_the_declared_staging(repo):
    sheets = clean_sheets()
    sheets["BKD-gamma"]["access"]["permissions"]["write_native_review"] = "w2"
    assert codes(run(repo, sheets)) == ["staging_mismatch"]


def test_a_card_the_repository_does_not_hold_unless_it_is_kept_elsewhere(repo):
    sheets = clean_sheets()
    sheets["BKD-alpha"]["paths"][0]["component"] = "L3-GONE"
    problems = run(repo, sheets)
    assert codes(problems) == ["card_missing"] and "docs/components/L3-gone.card.yaml" in problems[0].message


def test_a_switch_must_be_named_by_a_file_other_than_a_page(repo):
    sheets = clean_sheets()
    sheets["BKD-alpha"]["paths"][0]["switch"] = ["ONLY_IN_A_PAGE"]
    assert codes(run(repo, sheets)) == ["switch_unknown"]


def test_a_cited_file_that_is_gone(repo):
    sheets = clean_sheets()
    sheets["BKD-alpha"]["setup"] = ["Run ./sync/kinds.py, then sync/gone.py, then far/away.sh."]
    problems = run(repo, sheets)
    assert [(p.code, p.message) for p in problems] == [("path_missing", "no file sync/gone.py")]


def test_a_registry_that_is_gone(repo):
    (repo / "sync" / "kinds.py").write_text("OTHER = {}\n", encoding="utf-8")
    assert "registry_missing" in codes(run(repo, clean_sheets()))


def test_render_writes_a_page_per_sheet_and_check_finds_a_stale_one(repo, tmp_path, capsys):
    sheets_dir = tmp_path / "sheets"
    sheets_dir.mkdir()
    for sid, data in clean_sheets().items():
        (sheets_dir / f"{sid}.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    settings = tmp_path / "check.yaml"
    settings.write_text(yaml.safe_dump(SETTINGS), encoding="utf-8")
    out = tmp_path / "out"
    common = ["--sheets", str(sheets_dir), "--settings", str(settings), "--repo", str(repo)]
    assert bs.main(["check", *common]) == 0
    assert bs.main(["render", *common, "--out", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["BKD-alpha.md", "BKD-beta.md", "BKD-delta.md", "BKD-gamma.md",
                                                       "README.md"]
    page = (out / "BKD-gamma.md").read_text(encoding="utf-8")
    assert "> **Draft:**" in page and "| set_x | item | x (string, required) | exact | direct | item | - |" in page
    assert "streams (generated, from the declaration): record, state" in page and "Passed: p1, p2." in page
    assert bs.main(["render", *common, "--out", str(out), "--check"]) == 0
    (out / "BKD-alpha.md").write_text("edited by hand\n", encoding="utf-8")
    assert bs.main(["render", *common, "--out", str(out), "--check"]) == 1
    assert "stale: BKD-alpha.md" in capsys.readouterr().out


def test_the_command_exits_1_on_a_problem_and_prints_json(repo, tmp_path, capsys):
    sheets_dir = tmp_path / "sheets"
    sheets_dir.mkdir()
    bad = clean_sheets()
    bad["BKD-gamma"]["paths"][0]["does"] = ["fetch", "write"]
    for sid, data in bad.items():
        (sheets_dir / f"{sid}.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    settings = tmp_path / "check.yaml"
    settings.write_text(yaml.safe_dump(SETTINGS), encoding="utf-8")
    assert bs.main(["check", "--sheets", str(sheets_dir), "--settings", str(settings), "--repo", str(repo),
                    "--json"]) == 1
    assert [p["code"] for p in json.loads(capsys.readouterr().out)] == ["does_not_offered"]


def test_a_sheet_whose_id_is_not_its_file_name(tmp_path):
    (tmp_path / "BKD-a.yaml").write_text(yaml.safe_dump({"sheet": 1, "id": "BKD-b"}), encoding="utf-8")
    sheets, problems = bs.read_sheets(tmp_path)
    assert sheets == {} and [p.code for p in problems] == ["sheet_invalid"]


def test_the_tool_names_no_source_kind():
    text = (Path(bs.__file__)).read_text(encoding="utf-8").lower()
    for word in ("github", "jira", "sharepoint", "microsoft", "http_json", "knovas_connector"):
        assert word not in text, word
