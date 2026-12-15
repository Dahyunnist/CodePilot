from types import SimpleNamespace

import pytest

from scripts.readiness_eval import Guard, LIMIT, budget


class Stub:
    config = SimpleNamespace(max_completion_tokens=100)
    calls = 0

    def complete(self, *args, **kwargs):
        self.calls += 1
        raise TimeoutError()


def test_unknown_provider_outcome_stops_replay():
    client = Stub()
    meter = Guard(client)
    meter.select_fixture("public")
    with pytest.raises(TimeoutError):
        meter.complete([])
    with pytest.raises(budget.ModelClientError):
        meter.complete([])
    assert meter.uncertain and client.calls == 1


@pytest.mark.parametrize("calls,used", [(6, 0), (0, LIMIT)])
def test_meter_blocks_before_dispatch(calls, used):
    client = Stub()
    meter = Guard(client)
    meter.select_fixture("public")
    meter.provider_requests = calls
    meter.total_input_tokens = used
    with pytest.raises(budget.ModelClientError):
        meter.complete([])
    assert meter.blocked and not client.calls
