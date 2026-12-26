"""The command line every package made with ``knovas_connector_kit.rest`` has (its ``__main__`` calls ``main``).

    serve [--once]                                       run at the site behind Knovas Link (``site.py``)
    dump-stream --source KEY --out FILE|- [--settings F]  the source's complete record stream as JSON Lines
    record --source KEY --settings F --recording FILE    read the API once and keep its answers (``replay.Recorder``)
    replay --recording FILE --out FILE|-                 the stream those answers give, offline
    check --source KEY [--settings F]                    can the source be read? ``source.ok`` or a code
    declaration                                          the protocol 2.0 declaration as JSON

``dump-stream`` writes what brain-runner's record source reads (``plan --source records --stream FILE``): one
complete read from no earlier state, one stream message per line, keys sorted, every message checked against the
protocol's schema; a file is written whole or not at all, readable by its owner only. Settings: with ``--settings``, a
JSON object of the source's settings (``base_url``, ``max_pages``; both optional); without it, the source as Knovas
Link holds it from the Builder (``SYNC_LINK_URL``, ``SYNC_NAME``, ``SYNC_LINK_TOKEN_FILE``). The credential comes
from the environment only (``client.credential_from_environment``). Exit codes: 0 written; 2 usage, settings or
configuration; 3 an API call failed; 4 the listing was cut (nothing written). Standard error carries one line: the
code, or the counts; never an id, a value, the address or the credential.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, TextIO

from knovas_connector_kit import contracts
from knovas_connector_kit import site as site_module
from knovas_connector_kit.rest import replay as replay_module
from knovas_connector_kit.rest.client import Credential, RestError, credential_from_environment
from knovas_connector_kit.rest.connector import SETTINGS_KEYS
from knovas_connector_kit.rest.transport import Session

MAX_SETTINGS_BYTES = 64 * 1024


class CliError(Exception):
    def __init__(self, code: str, exit_code: int):
        super().__init__(code)
        self.code, self.exit_code = code, exit_code


def settings_from_file(path: str) -> dict:
    try:
        raw = Path(path).read_bytes()
        if len(raw) > MAX_SETTINGS_BYTES:
            raise ValueError("too large")
        found = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        raise CliError("cli.bad_settings_file", 2) from None
    if not isinstance(found, dict) or not set(found) <= set(SETTINGS_KEYS):
        raise CliError("cli.bad_settings_file", 2)
    return found


def lines(messages: list[dict]) -> str:
    return "".join(json.dumps(m, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for m in messages)


def write_whole(text: str, out: str, stdout: TextIO) -> None:
    if out == "-":
        stdout.write(text)
        stdout.flush()
        return
    target = Path(out)
    fd, tmp = tempfile.mkstemp(prefix=".dump-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Commands:
    """``make(source=, credential=, session=)`` builds the package's connector."""

    def __init__(self, make: Callable[..., Any], environ: Mapping[str, str] = os.environ, session: Any = None,
                 link: Any = None):
        self.make, self.environ, self.session, self.link = make, environ, session, link
        self.spec = make(source=lambda key: None, credential=lambda s: None).spec

    def source(self, key: str, settings_file: Optional[str]) -> dict:
        if settings_file:
            return {"key": key, "kind": self.spec.source_kind, "access": "read",
                    "settings": settings_from_file(settings_file)}
        try:
            link = self.link or site_module.link_client(self.environ, name=self.spec.name, kind=self.spec.source_kind,
                                                        version=self.spec.version)
            config = link.config()
        except site_module.SetupError:
            raise CliError("cli.no_link", 2) from None
        except site_module.LinkError as exc:
            raise CliError(f"cli.link_refused_{exc.status}", 2) from None
        except OSError:
            raise CliError("cli.link_unreachable", 2) from None
        found = next((s for s in config.get("sources") or [] if isinstance(s, dict) and s.get("key") == key), None)
        if found is None:
            raise CliError("cli.unknown_source", 2)
        if found.get("kind") != self.spec.source_kind:
            raise CliError("cli.not_this_kind", 2)
        return found

    def connector(self, source: dict, session: Any) -> Any:
        return self.make(source=lambda k: source if k == source["key"] else None,
                         credential=lambda s: credential_from_environment(s, self.spec.source_kind, self.environ),
                         session=session)

    def stream(self, key: str, source: dict, session: Any) -> list[dict]:
        try:
            messages = self.connector(source, session).read(key, None)
        except RestError as err:
            settings_codes = (".bad_settings", ".no_credential", ".unknown_source")
            raise CliError(err.code, 2 if err.code.endswith(settings_codes) else 3) from None
        if not any(m.get("type") == "generation" for m in messages):
            raise CliError("cli.listing_cut", 4)
        if not all(contracts.valid("stream-message.schema.json", m) for m in messages):
            raise CliError("cli.invalid_message", 3)
        return messages


def _counts(messages: list[dict]) -> str:
    records = sum(1 for m in messages if m["type"] == "record")
    generation = next((m["payload"]["id"] for m in messages if m["type"] == "generation"), "-")
    return f"{records} records, generation {generation}, {len(messages)} messages"


def main(argv: Optional[list[str]], make: Callable[..., Any], *, prog: str = "knovas-connector",
         environ: Mapping[str, str] = os.environ, session: Any = None, link: Any = None,
         stdout: TextIO = sys.stdout, stderr: TextIO = sys.stderr) -> int:
    ap = argparse.ArgumentParser(prog=prog, description="A connector over an HTTP/JSON API (connector protocol 2.0)")
    sub = ap.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="run at the site behind Knovas Link")
    serve.add_argument("--once", action="store_true")
    dump = sub.add_parser("dump-stream", help="one source's complete record stream as JSON Lines")
    dump.add_argument("--source", required=True)
    dump.add_argument("--out", required=True)
    dump.add_argument("--settings")
    rec = sub.add_parser("record", help="read the API once and keep its answers for offline tests")
    rec.add_argument("--source", required=True)
    rec.add_argument("--settings", required=True)
    rec.add_argument("--recording", required=True)
    rep = sub.add_parser("replay", help="the stream a recording gives, offline")
    rep.add_argument("--recording", required=True)
    rep.add_argument("--out", required=True)
    rep.add_argument("--source", default=replay_module.ReplayHarness.source, help="the source key the messages name")
    chk = sub.add_parser("check", help="can the source be read?")
    chk.add_argument("--source", required=True)
    chk.add_argument("--settings")
    sub.add_parser("declaration", help="the protocol 2.0 declaration")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    commands = Commands(make, environ, session, link)
    spec = commands.spec
    try:
        if args.command == "declaration":
            print(json.dumps(make(source=lambda k: None, credential=lambda s: None).declaration(), indent=2,
                             sort_keys=True), file=stdout)
            return 0
        if args.command == "dump-stream":
            messages = commands.stream(args.source, commands.source(args.source, args.settings), session)
            write_whole(lines(messages), args.out, stdout)
            print(f"dump-stream: {_counts(messages)}", file=stderr)
            return 0
        if args.command == "record":
            source = commands.source(args.source, args.settings)
            base = commands.connector(source, None).settings_of(source)["base_url"]
            recorder = replay_module.Recorder(session if session is not None else Session(), base)
            messages = commands.stream(args.source, source, recorder)
            recorder.write(Path(args.recording))
            print(f"record: {len(recorder.exchanges)} answers kept; {_counts(messages)}", file=stderr)
            return 0
        if args.command == "replay":
            try:
                recording = replay_module.load(Path(args.recording))
            except (OSError, ValueError):
                raise CliError("cli.bad_recording", 2) from None
            source = {"key": args.source, "kind": spec.source_kind, "access": "read",
                      "settings": {"base_url": recording["base_url"]}}
            replay = replay_module.Replay(recording)
            host = recording["base_url"].split("://", 1)[1].split("/", 1)[0]
            maker = make(source=lambda k: source if k == source["key"] else None,
                         credential=lambda s: Credential("replay", host), session=replay)
            try:
                messages = maker.read(source["key"], None)
            except RestError as err:
                raise CliError(err.code, 3) from None
            write_whole(lines(messages), args.out, stdout)
            print(f"replay: {_counts(messages)}", file=stderr)
            return 0
        if args.command == "check":
            source = commands.source(args.source, args.settings)
            code = commands.connector(source, session).check(source)
            print(f"check: {code}", file=stderr)
            return 0 if code == "source.ok" else 3
        return site_module.serve(make, name=spec.name, kind=spec.source_kind, version=spec.version,
                                 credential=lambda s: credential_from_environment(s, spec.source_kind, environ),
                                 environ=environ, once=bool(getattr(args, "once", False)), session=session)
    except CliError as err:
        print(f"{args.command or 'serve'}: {err.code}", file=stderr)
        return err.exit_code
    except OSError as exc:
        print(f"{args.command or 'serve'}: cli.not_written ({type(exc).__name__})", file=stderr)
        return 2
