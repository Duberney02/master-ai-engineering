"""Privacy-test helpers: prove that the log capture really sees the event BEFORE asserting the absence of content.

`capsys` does not reliably see structlog events (the result depends on test order and on how structlog was configured),
so a "nothing sensitive was printed" assertion over it can be vacuous. These helpers use `structlog.testing.capture_logs`
and require the expected event to be present, so an empty capture fails instead of passing.
"""

from structlog.testing import capture_logs


def require_event(logs: list[dict], event: str) -> dict:
    found = [entry for entry in logs if entry.get("event") == event]
    assert found, (
        f"the expected event {event!r} was not captured (captured: {[e.get('event') for e in logs]}): the check would be vacuous"
    )
    return found[-1]


def assert_no_leak(logs: list[dict], *secrets: str) -> None:
    text = repr(logs)
    for secret in secrets:
        assert secret not in text, "sensitive content found in the captured logs"


__all__ = ["assert_no_leak", "capture_logs", "require_event"]
