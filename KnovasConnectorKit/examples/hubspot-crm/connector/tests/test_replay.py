"""The stream the hubspot-crm connector makes from its recording (``recordings/main.json``), offline, is the expected
stream (``expected-stream.jsonl``), message by message; the same answers give the same stream; every message is of the
protocol. After a change of connector.json, the transform or the recording, write the expected stream again and read
the difference before committing it:

    KNOVAS_WRITE_EXPECTED=1 python -m pytest -q tests/test_replay.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from knovas_connector_kit import contracts
from knovas_connector_kit.rest.cli import lines

from harness import make_harness

EXPECTED = Path(__file__).resolve().parent / "expected-stream.jsonl"


def stream() -> list[dict]:
    h = make_harness()
    return h.connector.read(h.source, None)


def test_the_recording_gives_the_expected_stream():
    got = lines(stream())
    if os.environ.get("KNOVAS_WRITE_EXPECTED") == "1":
        EXPECTED.write_text(got, encoding="utf-8", newline="\n")
    want = EXPECTED.read_text(encoding="utf-8")
    assert got.splitlines() == want.splitlines(), "the stream differs: read the difference, then write it again"


def test_the_stream_is_of_the_protocol_and_complete():
    messages = stream()
    assert all(contracts.valid("stream-message.schema.json", m) for m in messages)
    assert [m["type"] for m in messages[-2:]] == ["generation", "state"]
    assert stream() == messages


def test_a_second_read_from_the_state_reports_nothing_gone():
    h = make_harness()
    first = h.connector.read(h.source, None)
    again = h.connector.read(h.source, first[-1]["state"])
    assert not [m for m in again if m["type"] == "tombstone"]
    assert json.dumps(again) == json.dumps(first)
