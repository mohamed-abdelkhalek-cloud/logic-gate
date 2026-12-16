import pytest

from client.fetch import HTTPError, fetch_scan


def flaky(failures, result=b"scan"):
    """Transport that raises each item in `failures` in turn, then succeeds."""
    calls = []

    def transport(scan_id, token):
        calls.append(scan_id)
        if len(calls) <= len(failures):
            raise failures[len(calls) - 1]
        return result

    transport.calls = calls
    return transport


@pytest.mark.criterion("ac1")
def test_retries_5xx_then_succeeds():
    t = flaky([HTTPError(503), TimeoutError()])
    assert fetch_scan("s1", t, sleep=lambda d: None) == b"scan"
    assert len(t.calls) == 3


@pytest.mark.criterion("ac1")
def test_gives_up_after_3_attempts():
    t = flaky([HTTPError(500)] * 10)
    with pytest.raises(HTTPError):
        fetch_scan("s1", t, sleep=lambda d: None)
    assert len(t.calls) == 3


@pytest.mark.criterion("ac2")
def test_no_retry_on_4xx():
    t = flaky([HTTPError(404)])
    with pytest.raises(HTTPError):
        fetch_scan("s1", t, sleep=lambda d: None)
    assert len(t.calls) == 1


@pytest.mark.criterion("ac3")
def test_exponential_backoff():
    delays = []
    t = flaky([HTTPError(502), HTTPError(502)])
    fetch_scan("s1", t, sleep=delays.append)
    assert delays == [0.5, 1.0]
