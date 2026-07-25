from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from greenflags.auth_readiness import (
    PlatformAuthProbe,
    auth_cookie_fingerprint,
    decide_auth_readiness,
)


def _probe(status: str, *, fingerprint: str = "fingerprint") -> PlatformAuthProbe:
    return PlatformAuthProbe(
        platform="xhs",
        fingerprint=fingerprint,
        status=status,
        credential_source="cookie",
        probed_at_mono=100.0,
        probed_at_utc=(datetime.now(tz=UTC) - timedelta(seconds=1)).isoformat(),
    )


@pytest.mark.parametrize(
    ("credentials_present", "cached_probe", "force", "expected"),
    [
        (False, None, False, "require_login"),
        (True, None, False, "probe_now"),
        (True, _probe("authenticated"), False, "allow"),
        (True, _probe("expired"), False, "require_login"),
        (False, _probe("missing"), False, "require_login"),
        (True, _probe("probe_failed"), False, "block_ambiguous"),
        (True, _probe("busy"), False, "block_ambiguous"),
        (True, _probe("authenticated"), True, "probe_now"),
    ],
)
def test_readiness_policy_matrix(
    credentials_present: bool,
    cached_probe: PlatformAuthProbe | None,
    force: bool,
    expected: str,
) -> None:
    assert (
        decide_auth_readiness(
            platform="xhs",
            fingerprint="fingerprint",
            credentials_present=credentials_present,
            cached_probe=cached_probe,
            force_active_preflight=force,
            cache_ttl_seconds=1800,
            now_monotonic=101.0,
            mono_keys={("xhs", "fingerprint")},
        )
        == expected
    )


def test_changed_fingerprint_misses_cached_expiry() -> None:
    assert (
        decide_auth_readiness(
            platform="xhs",
            fingerprint="new-fingerprint",
            credentials_present=True,
            cached_probe=_probe("expired"),
            cache_ttl_seconds=1800,
        )
        == "probe_now"
    )


def test_non_local_mono_timestamp_uses_utc_fallback() -> None:
    probe = _probe("authenticated")
    assert (
        decide_auth_readiness(
            platform="xhs",
            fingerprint="fingerprint",
            credentials_present=True,
            cached_probe=probe,
            cache_ttl_seconds=1800,
            now_monotonic=10_000_000,
            mono_keys=set(),
        )
        == "allow"
    )


def test_future_utc_timestamp_is_cache_miss() -> None:
    probe = _probe("authenticated")
    probe = PlatformAuthProbe(
        **{
            **probe.__dict__,
            "probed_at_utc": (datetime.now(tz=UTC) + timedelta(seconds=1)).isoformat(),
        }
    )
    assert (
        decide_auth_readiness(
            platform="xhs",
            fingerprint="fingerprint",
            credentials_present=True,
            cached_probe=probe,
            cache_ttl_seconds=1800,
            mono_keys=set(),
        )
        == "probe_now"
    )


def test_cookie_fingerprint_does_not_expose_cookie_value() -> None:
    assert auth_cookie_fingerprint(None) == "none"
    assert auth_cookie_fingerprint("session=secret") != "session=secret"
