"""Pure platform-auth readiness policy and credential fingerprint helpers."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

AuthReadinessDecision = Literal["allow", "require_login", "probe_now", "block_ambiguous"]
ProbeStatus = Literal["authenticated", "expired", "missing", "probe_failed", "busy"]

_VALID_PROBE_STATUSES = frozenset({"authenticated", "expired", "missing", "probe_failed", "busy"})

probe_cache_mono_keys: set[tuple[str, str]] = set()


@dataclass(frozen=True)
class PlatformAuthProbe:
    platform: str
    fingerprint: str
    status: str
    credential_source: str
    probed_at_mono: float
    probed_at_utc: str


def auth_cookie_fingerprint(cookie: str | None) -> str:
    """Return a non-secret identity for an effective authentication cookie."""

    if not cookie:
        return "none"
    return hashlib.sha256(cookie.encode("utf-8")).hexdigest()


def probe_cache_key(platform: str, fingerprint: str) -> tuple[str, str]:
    return (platform, fingerprint)


def cache_entry_is_valid(
    probe: PlatformAuthProbe,
    *,
    cache_ttl_seconds: float,
    now_monotonic: float | None = None,
    now_utc: datetime | None = None,
    mono_keys: set[tuple[str, str]] | None = None,
) -> bool:
    """Check probe freshness, using monotonic time only for locally written rows."""

    if probe.status not in _VALID_PROBE_STATUSES:
        return False
    key = probe_cache_key(probe.platform, probe.fingerprint)
    known_mono_keys = probe_cache_mono_keys if mono_keys is None else mono_keys
    if key in known_mono_keys:
        mono_age = (
            time.monotonic() if now_monotonic is None else now_monotonic
        ) - probe.probed_at_mono
        return 0 <= mono_age < cache_ttl_seconds
    try:
        probed_at = datetime.fromisoformat(probe.probed_at_utc)
    except (TypeError, ValueError):
        return False
    if probed_at.tzinfo is None:
        return False
    utc_age = (datetime.now(tz=UTC) if now_utc is None else now_utc) - probed_at.astimezone(
        UTC
    )
    return 0 <= utc_age.total_seconds() < cache_ttl_seconds


def _cache_timestamp_is_sane(
    probe: PlatformAuthProbe,
    *,
    now_monotonic: float | None,
    now_utc: datetime | None,
    mono_keys: set[tuple[str, str]] | None,
) -> bool:
    key = probe_cache_key(probe.platform, probe.fingerprint)
    known_mono_keys = probe_cache_mono_keys if mono_keys is None else mono_keys
    if key in known_mono_keys:
        return (
            time.monotonic() if now_monotonic is None else now_monotonic
        ) >= probe.probed_at_mono
    try:
        probed_at = datetime.fromisoformat(probe.probed_at_utc)
    except (TypeError, ValueError):
        return False
    if probed_at.tzinfo is None:
        return False
    now = datetime.now(tz=UTC) if now_utc is None else now_utc
    return now >= probed_at.astimezone(UTC)


def probe_cache_is_corrupt(
    probe: PlatformAuthProbe,
    *,
    now_monotonic: float | None = None,
    now_utc: datetime | None = None,
    mono_keys: set[tuple[str, str]] | None = None,
) -> bool:
    return probe.status not in _VALID_PROBE_STATUSES or not _cache_timestamp_is_sane(
        probe,
        now_monotonic=now_monotonic,
        now_utc=now_utc,
        mono_keys=mono_keys,
    )


def decide_auth_readiness(
    *,
    platform: str,
    fingerprint: str,
    credentials_present: bool,
    cached_probe: PlatformAuthProbe | None,
    force_active_preflight: bool = False,
    cache_ttl_seconds: float = 1800,
    now_monotonic: float | None = None,
    now_utc: datetime | None = None,
    mono_keys: set[tuple[str, str]] | None = None,
) -> AuthReadinessDecision:
    """Choose the next safe auth step without performing I/O."""

    if force_active_preflight:
        return "probe_now"
    if cached_probe is not None and (
        cached_probe.platform != platform or cached_probe.fingerprint != fingerprint
    ):
        cached_probe = None
    if cached_probe is not None and cached_probe.status in {"expired", "missing"}:
        if _cache_timestamp_is_sane(
            cached_probe,
            now_monotonic=now_monotonic,
            now_utc=now_utc,
            mono_keys=mono_keys,
        ):
            return "require_login"
    if cached_probe is not None and cache_entry_is_valid(
        cached_probe,
        cache_ttl_seconds=cache_ttl_seconds,
        now_monotonic=now_monotonic,
        now_utc=now_utc,
        mono_keys=mono_keys,
    ):
        if cached_probe.status == "authenticated":
            return "allow"
        return "block_ambiguous"
    return "probe_now" if credentials_present else "require_login"
