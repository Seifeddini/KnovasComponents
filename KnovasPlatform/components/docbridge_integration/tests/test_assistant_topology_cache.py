"""One person's graph topology is kept between answers (the founder, 2026-11-30: answers too slow; reading the demo
tenant's nodes and edges took about 5 s of every answer).

Kept per person (the reads are that person's), never shared between people, read again after
graph_reads.TOPOLOGY_CACHE_SECONDS, and not kept at all without a person's key.
"""
from __future__ import annotations

import pytest

from assistant import graph_reads as gr


class CountingPort:
    def __init__(self):
        self.paths = []

    def get(self, path):
        self.paths.append(path)
        if path == "/node-types":
            return {"node_types": [{"id": "t-1", "name": "Akte"}]}
        if path == "/nodes":
            return {"nodes": [{"id": "n-1", "name": "2024-017", "node_type_id": "t-1"}]}
        if path == "/edges":
            return {"edges": []}
        return None


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def empty_cache():
    gr._topology_cache.clear()
    yield
    gr._topology_cache.clear()


def _topology(port, key, clock):
    return gr.GraphSession(port, cache_key=key, clock=clock).topology()


def test_one_person_reads_the_topology_once_for_several_answers():
    port, clock = CountingPort(), Clock()
    first = _topology(port, "person-a", clock)
    clock.now += 60
    second = _topology(port, "person-a", clock)
    assert second is first
    assert port.paths == ["/node-types", "/nodes", "/edges"]


def test_two_people_never_share_a_topology():
    port, clock = CountingPort(), Clock()
    _topology(port, "person-a", clock)
    _topology(port, "person-b", clock)
    assert port.paths.count("/nodes") == 2


def test_it_is_read_again_after_it_expires():
    port, clock = CountingPort(), Clock()
    _topology(port, "person-a", clock)
    clock.now += gr.TOPOLOGY_CACHE_SECONDS + 1
    _topology(port, "person-a", clock)
    assert port.paths.count("/edges") == 2


@pytest.mark.parametrize("key", [None, ""])
def test_without_a_person_nothing_is_kept(key):
    port, clock = CountingPort(), Clock()
    _topology(port, key, clock)
    _topology(port, key, clock)
    assert port.paths.count("/nodes") == 2 and gr._topology_cache == {}


def test_at_most_so_many_people_are_kept():
    port, clock = CountingPort(), Clock()
    for n in range(gr.TOPOLOGY_CACHE_PEOPLE + 5):
        clock.now += 1
        _topology(port, f"person-{n}", clock)
    assert len(gr._topology_cache) == gr.TOPOLOGY_CACHE_PEOPLE
