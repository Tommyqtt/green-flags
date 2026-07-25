"""Typed authentication failures emitted by live-crawl integrations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_ADAPTER_FAILURE_CLASSIFICATIONS = frozenset(
    {"auth_rejected", "transport", "rate_limited", "upstream", "busy", "unknown"}
)


class AdapterCallError(RuntimeError):
    """A typed MCP adapter failure that must not become an empty crawl result."""

    def __init__(
        self,
        *,
        classification: str,
        platform: str | None = None,
        message: str = "",
        phase: str = "search",
        retryable: bool = False,
        credential_source: str = "",
        evidence: str = "",
    ) -> None:
        self.classification = classification
        self.platform = platform
        self.phase = phase
        self.retryable = retryable
        self.credential_source = credential_source
        self.evidence = evidence
        super().__init__(message or "platform adapter call failed")


class AuthRejectedError(AdapterCallError):
    """The platform rejected the credentials used for a crawl operation."""

    def __init__(
        self,
        *,
        platform: str | None = None,
        message: str = "",
        phase: str = "search",
        evidence: str = "",
    ) -> None:
        super().__init__(
            classification="auth_rejected",
            platform=platform,
            message=message or "platform authentication was rejected",
            phase=phase,
            retryable=False,
            evidence=evidence,
        )


def raise_if_adapter_error(value: object, *, platform: str | None = None) -> None:
    """Raise any typed adapter failure transported as a payload or exception."""

    if isinstance(value, AdapterCallError):
        raise value
    payload = _adapter_error_payload(value)
    if payload is None:
        return
    classification = str(payload.get("classification") or "unknown")
    resolved_platform = str(payload.get("platform") or platform or "") or None
    message = str(payload.get("message") or "platform adapter call failed")
    phase = str(payload.get("phase") or "search")
    evidence = str(payload.get("evidence") or "")
    if classification == "auth_rejected":
        raise AuthRejectedError(
            platform=resolved_platform,
            message=message,
            phase=phase,
            evidence=evidence,
        )
    raise AdapterCallError(
        classification=classification,
        platform=resolved_platform,
        message=message,
        phase=phase,
        retryable=bool(payload.get("retryable", False)),
        credential_source=str(payload.get("credential_source") or ""),
        evidence=evidence,
    )


def _adapter_error_payload(value: object) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        classification = value.get("classification")
        if classification in _ADAPTER_FAILURE_CLASSIFICATIONS:
            return value
        error = value.get("error")
        if (
            isinstance(error, Mapping)
            and error.get("classification") in _ADAPTER_FAILURE_CLASSIFICATIONS
        ):
            return error
    classification = getattr(value, "classification", None)
    if classification in _ADAPTER_FAILURE_CLASSIFICATIONS:
        return {
            "platform": getattr(value, "platform", None),
            "classification": classification,
            "retryable": getattr(value, "retryable", False),
            "credential_source": getattr(value, "credential_source", ""),
            "message": str(value),
            "phase": getattr(value, "phase", "search"),
            "evidence": getattr(value, "evidence", ""),
        }
    if isinstance(value, BaseException):
        for argument in value.args:
            payload = _adapter_error_payload(argument)
            if payload is not None:
                return payload
    return None
