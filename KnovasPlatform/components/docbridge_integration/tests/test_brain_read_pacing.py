"""BET-2026-12-ai-center (AIC-E11): the Platform's own Brain reads keep to the company's rate (agents_view/people.py:
``_facts`` and ``_patient``).

The Brain admits a company's reads at a rate and counts a facts batch as one read per node it names: 45 nodes in
one batch were refused (429) for a company on the standard plan while 10 passed (measured 20 Dec 2026, both demo
companies). A refusal for rate is waited out here; every other failure fails as before.
"""
from __future__ import annotations

import pytest

from agents_view import people
from test_agents_view import fact


class Time:
    def __init__(self):
        self.now, self.slept = 1000.0, []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def time(monkeypatch):
    t = Time()
    monkeypatch.setattr(people, "_clock", t.clock)
    monkeypatch.setattr(people, "_sleep", t.sleep)
    monkeypatch.setattr(people, "_paced_until", 0.0)
    return t


class Brain:
    """Admits a facts batch per node it names: ``room`` nodes now, ``refill`` more for every second waited."""

    def __init__(self, time, *, room=10 ** 6, refill=0, largest=10 ** 6, fail=None):
        self.time, self.room, self.refill, self.largest, self.fail = time, room, refill, largest, fail
        self.batches, self.refused, self.at = [], 0, time.now

    def graph_schema(self, type_id):
        return []

    def graph_facts_batch(self, ids):
        self.room += self.refill * (self.time.now - self.at)
        self.at = self.time.now
        if self.fail:
            return self.fail, None
        if len(ids) > self.largest or len(ids) > self.room:
            self.refused += 1
            return 429, {"error": "too_many_requests"}
        self.room -= len(ids)
        self.batches.append(len(ids))
        return 200, {"data": {"facts_by_node": {i: [fact("key", "K-" + i)] for i in ids}}}


def ids(n):
    return [f"N{i:03d}" for i in range(n)]


class TestFacts:
    def test_a_company_whose_rate_suffices_reads_in_one_batch_as_before(self, time):
        brain = Brain(time)
        found = people._facts(brain, ids(120))
        assert brain.batches == [120] and time.slept == [] and found["N119"] == {"key": "K-N119"}

    def test_more_than_one_batch_may_name_is_cut_at_500(self, time):
        brain = Brain(time)
        assert len(people._facts(brain, ids(620))) == 620 and brain.batches == [500, 120]

    def test_a_refused_batch_is_asked_again_with_fewer_nodes_at_once(self, time):
        brain = Brain(time, room=45, largest=40)                 # 45 in one batch is refused, 20 pass
        found = people._facts(brain, ids(45))
        assert brain.batches == [20, 20, 5] and time.slept == []
        assert sorted(found) == ids(45) and found["N044"] == {"key": "K-N044"}

    def test_a_small_batch_that_is_refused_waits_a_second_and_asks_again(self, time):
        brain = Brain(time, room=25, refill=20, largest=40)
        found = people._facts(brain, ids(45))
        assert sorted(found) == ids(45)
        assert brain.batches == [20, 10, 10, 5] and time.slept == [1.0]       # 20 pass, 20 do not, a second, then tens

    def test_it_gives_up_when_the_brain_keeps_refusing(self, time):
        brain = Brain(time, room=0)
        with pytest.raises(LookupError):
            people._facts(brain, ids(5))
        assert len(time.slept) == 6 and sum(time.slept) <= people.RATE_PATIENCE_SECONDS

    def test_the_patience_is_per_batch_so_a_long_read_that_moves_goes_on(self, time):
        brain = Brain(time, room=0, refill=10, largest=40)       # ten nodes a second: 100 nodes need ten seconds
        assert len(people._facts(brain, ids(100))) == 100 and sum(time.slept) > people.RATE_PATIENCE_SECONDS

    def test_after_a_refusal_batches_start_small_for_a_while(self, time):
        brain = Brain(time, largest=40)
        people._facts(brain, ids(45))
        assert brain.refused == 1
        people._facts(brain, ids(45))
        assert brain.refused == 1 and brain.batches == [20, 20, 5, 20, 20, 5]     # the second read was never refused
        time.now += people.PACED_SECONDS + 1
        brain.largest = 10 ** 6
        people._facts(brain, ids(45))
        assert brain.batches[-1] == 45                                             # and large again afterwards

    def test_any_other_refusal_fails_at_once(self, time):
        for status in (403, 500, 503, 599):
            with pytest.raises(LookupError):
                people._facts(Brain(time, fail=status), ids(3))
        assert time.slept == []

    def test_no_node_is_no_read(self, time):
        brain = Brain(time)
        assert people._facts(brain, []) == {} and brain.batches == []


class Refused(Exception):
    def __init__(self, status):
        self.status = status


class TestPatient:
    def test_a_read_refused_for_rate_is_asked_again_a_second_later(self, time):
        answers = [Refused(429), Refused(429), ["types"]]

        def read():
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        assert people._patient(read) == ["types"] and time.slept == [1.0, 1.0]

    def test_it_gives_up_with_the_refusal_itself(self, time):
        def read():
            raise Refused(429)

        with pytest.raises(Refused):
            people._patient(read)
        assert len(time.slept) == 6

    def test_any_other_error_is_raised_at_once(self, time):
        for error in (Refused(503), Refused(403), LookupError("x"), PermissionError("nobody signed in")):
            def read(error=error):
                raise error

            with pytest.raises(type(error)):
                people._patient(read)
        assert time.slept == []

    def test_the_type_list_and_the_node_list_are_read_patiently(self, time):
        class Brain:
            calls = 0

            def graph_node_types(self):
                Brain.calls += 1
                if Brain.calls == 1:
                    raise Refused(429)
                return [{"id": "t-person", "name": "Person"}]

            def graph_nodes(self, node_type_id=None, q=None):
                Brain.calls += 1
                if Brain.calls == 3:
                    raise Refused(429)
                return [{"id": "N1", "name": "Anna"}, {"name": "ohne Id"}, "kein Knoten"]

        assert people._type_id(Brain(), "Person") == "t-person"
        assert people._nodes_of(Brain(), "t-person") == [{"id": "N1", "name": "Anna"}]
        assert time.slept == [1.0, 1.0]
