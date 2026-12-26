"""What a dry run, an apply and a check are for the Knovas Connector: its own scan and upload.

A dry run scans the folders and keeps the list of documents it would send, and of those it would remove from the Brain:
tracked documents a complete scan no longer found (SS-1184, GI-CONN-02). An apply sends only the listed ones, once,
from the body the dry run used; a document that appeared since waits for the next dry run. It removes the listed ones
too, unless the deletion guard held them (``sync.deletion_guard``: more than 20 % and at least 3 of the tracked
documents, or a source that came back empty): then the dry run and the apply report ``held``, nothing is removed, and the
removals wait for a person's ``approve_plan`` in the Platform (``reject_plan`` drops them). The upload itself never
removes anything (ingestion.delete_on_remove is false): only the listed removals leave, after the person saw their
count. The lists stay on the connector's state volume, readable by its own user only; only counts leave.

What to read comes from the workspace's sources (the Platform's /config). A connector enrolled with no such source, an
installation that already has a saved folder list, keeps that list, with its access groups and fields.

A folder's access groups are a choice someone has to make: a source without one is refused rather than sent unrestricted
(GI-ACCESSROLES). «alle» says the whole tenant may read it.
"""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping, Optional

from config import get_config
from platform_link.agent import Outcome
from sync.default_sync_body import build_default_sync_body
from sync.sync_config import load_sync_config
from sync.knovas_uploader import SemantixUploader
from sync.sync_executor import SyncRunResult, _needs_upload, remove_documents, scan_with_removals
from sync.sync_scheduler import SyncRunContext, load_last_sync_body, run_one_time, stop_continuous
from sync.sync_state import SyncStateStore
from util.schema import validate_sync_request

log = logging.getLogger("platform_link")
SOURCE_KIND = "knovas_connector"
ALL = "alle"
COUNT_LIMIT = 200_000
#: The name a held set of removals carries in the Platform's run report (``held: [{mapping, retire, share}]``).
HELD_MAPPING = "documents"


def _private_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)       # behind Knovas Link no enrolment has made the folder
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _groups(source: Mapping[str, Any]) -> Optional[list[str]]:
    """The source's access groups; [] for the whole tenant; None when nobody chose."""
    raw = str((source.get("settings") or {}).get("access_groups") or "").strip()
    if not raw:
        return None
    if raw.lower() == ALL:
        return []
    return list(dict.fromkeys(g.strip() for g in raw.split(",") if g.strip()))


def _folder(source: Mapping[str, Any], root: str) -> Optional[Path]:
    folder = str((source.get("settings") or {}).get("folder") or "").replace("\\", "/").strip("/")
    if ".." in folder.split("/"):
        return None
    return Path(root) / folder if folder else Path(root)


class ConnectorOperations:
    def __init__(self, folder: Path):
        self.plan_path = Path(folder) / "plan.json"
        #: Removals an apply held back, waiting for a person's approve_plan or reject_plan.
        self.held_path = Path(folder) / "held_removals.json"

    # -------------------------------------------------------- what to read

    @staticmethod
    def _sources(config: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        return [s for s in config.get("sources") or [] if s.get("kind") == SOURCE_KIND]

    def _body(self, config: Mapping[str, Any]) -> tuple[Optional[dict], Optional[str]]:
        """(the sync body, or None with the code that says why)."""
        cfg = get_config()
        sources = self._sources(config)
        if sources:
            root = cfg.rc_watch_roots[0] if cfg.rc_watch_roots else "/sources"
            entries = []
            for s in sources:
                groups, folder = _groups(s), _folder(s, root)
                if groups is None:
                    return None, "documents.no_access_choice"
                if folder is None:
                    return None, "fetch.bad_folder"
                entry: dict[str, Any] = {"path": str(folder), "recursive": True}
                if groups:
                    entry["access_groups"] = groups
                entries.append(entry)
            body = build_default_sync_body(cfg)
            # The default's 30-day limit is for an installation nobody configured; here a person chose this folder, and
            # the dry run shows what would be sent.
            body["filters"].pop("max_document_age_seconds", None)
            body["sources"] = entries
        else:
            saved = load_last_sync_body()
            if not saved:
                return None, "config.nothing_to_run"
            body = copy.deepcopy(saved)
        body.setdefault("ingestion", {})["delete_on_remove"] = False
        errors = validate_sync_request(body)
        if errors:
            return None, "documents.bad_config"
        return body, None

    # -------------------------------------------------------- the protocol's operations

    def check(self, source: Mapping[str, Any], config: Mapping[str, Any]) -> tuple[str, dict]:
        from m365.source import m365_configured

        if source.get("kind") != SOURCE_KIND:
            return "source.kind_unknown", {}
        if source.get("access", "read") != "read":
            return "source.write_unsupported", {}
        if _groups(source) is None:
            return "documents.no_access_choice", {}
        if not m365_configured():
            cfg = get_config()
            folder = _folder(source, cfg.rc_watch_roots[0] if cfg.rc_watch_roots else "/sources")
            if folder is None:
                return "fetch.bad_folder", {}
            if not folder.is_dir():
                return "fetch.folder_missing", {}
            if not os.access(folder, os.R_OK | os.X_OK):
                return "fetch.folder_unreadable", {}
            files, capped = 0, False
            for _, _, names in os.walk(folder):
                files += len(names)
                if files >= COUNT_LIMIT:
                    files, capped = COUNT_LIMIT, True
                    break
            if files == 0:
                return "fetch.folder_empty", {}
            mapped = [m for m in config.get("mappings") or []
                      if m.get("workspace") == source.get("workspace") and m.get("source") == source.get("key")]
            if mapped:
                return "documents.mappings_not_run", {"files": files}
            return "source.ok", {"files": files, **({"capped": 1} if capped else {})}
        return "source.ok", {}

    def dry_run(self, config: Mapping[str, Any]) -> Outcome:
        self.plan_path.unlink(missing_ok=True)
        body, why = self._body(config)
        if body is None:
            return Outcome(status="failed", errors=1, codes=[str(why)])
        for s in self._sources(config):
            code, _ = self.check(s, config)
            if code not in ("source.ok", "documents.mappings_not_run"):
                return Outcome(status="failed", errors=1, codes=[code])
        summary, removals, verdict = scan_with_removals(body, sync_config=load_sync_config())
        paths = [d.relative_path for d in summary.documents if _needs_upload(d.status, "incremental")]
        held = bool(verdict is not None and verdict.tripped)
        _private_json(self.plan_path, {"body": body, "paths": paths, "remove": removals, "held": held})
        return Outcome(status="held" if held else "ok", added=summary.pending,
                       changed=summary.modified + summary.fields_changed, retired=len(removals),
                       held=self._held_report(len(removals), verdict) if held else [],
                       codes=[f"guard.{r}" for r in verdict.reasons] if held else [])

    @staticmethod
    def _held_report(count: int, verdict: Any) -> list[dict]:
        return [{"mapping": HELD_MAPPING, "retire": {"document": count},
                 "share": float(verdict.share) if verdict is not None else None}]

    @staticmethod
    def _remove(body: dict, removals: list[str]) -> tuple[int, int]:
        """Remove the listed documents that are still tracked; (removed, errors)."""
        if not removals:
            return 0, 0
        state = SyncStateStore()
        try:
            tracked = set(state.list_tracked_paths())
            still = [r for r in removals if r in tracked]
            result = SyncRunResult()
            removed = remove_documents(body, SemantixUploader(), state, still, result)
        finally:
            state.close()
        return removed, len(result.errors)

    def apply(self, config: Mapping[str, Any]) -> Outcome:
        """Send what the last dry run listed, from the body it used. Without one it refuses; the plan is used once."""
        if not self.plan_path.exists():
            return Outcome(status="failed", errors=1, codes=["apply.no_dry_run"])
        plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
        paths = frozenset(plan.get("paths") or [])
        state, result = run_one_time(SyncRunContext(sync_body=plan["body"], sync_config=load_sync_config(), only_paths=paths))
        if state == "already_running":
            return Outcome(status="failed", errors=1, codes=["run.busy"])
        self.plan_path.unlink(missing_ok=True)
        errors = len(result.errors or [])
        codes = [f"run.{result.paused_reason}"] if result.paused_reason else []
        if result.files_uploaded + errors < len(paths):
            codes.append("apply.partial")
        removals = list(plan.get("remove") or [])
        retired, held = 0, []
        if removals and plan.get("held"):
            # The guard held them in the dry run: they wait for a person (approve_plan), the uploads went.
            _private_json(self.held_path, {"body": plan["body"], "remove": removals})
            held = self._held_report(len(removals), None)
            codes.append("apply.removals_held")
        elif removals and not (errors or result.paused_reason):
            retired, failed = self._remove(plan["body"], removals)
            errors += failed
        status = "failed" if errors or result.paused_reason else ("held" if held else "ok")
        return Outcome(status=status, added=int(result.files_uploaded), retired=retired, errors=errors, codes=codes,
                       held=held)

    def approve(self, config: Mapping[str, Any]) -> Outcome:
        """A person approved the held removals (the Platform's approve_plan): remove exactly the held list, once."""
        if not self.held_path.exists():
            if self.plan_path.exists():
                plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
                if plan.get("held"):
                    # Approved straight from the dry run: the apply runs with the removals let through.
                    plan["held"] = False
                    _private_json(self.plan_path, plan)
                    return self.apply(config)
            return Outcome(status="failed", errors=1, codes=["approve.nothing_held"])
        held = json.loads(self.held_path.read_text(encoding="utf-8"))
        self.held_path.unlink(missing_ok=True)
        retired, errors = self._remove(held["body"], list(held.get("remove") or []))
        return Outcome(status="failed" if errors else "ok", retired=retired, errors=errors)

    def reject(self) -> None:
        """A person rejected the held removals (reject_plan): they are dropped; the documents stay in the Brain until a
        later dry run lists them again."""
        self.held_path.unlink(missing_ok=True)
        if self.plan_path.exists():
            plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
            if plan.get("held"):
                plan["remove"], plan["held"] = [], False
                _private_json(self.plan_path, plan)

    def stop(self) -> None:
        stop_continuous()
