"""Typed, sanitized adapter failures."""

from __future__ import annotations


class AdapterError(RuntimeError):
    """Base error with a machine-readable failure classification."""

    def __init__(
        self,
        *,
        platform: str,
        phase: str,
        classification: str,
        retryable: bool,
        message: str,
        credential_source: str,
        evidence: str = "",
    ) -> None:
        super().__init__(message)
        self.platform = platform
        self.phase = phase
        self.classification = classification
        self.retryable = retryable
        self.credential_source = credential_source
        self.evidence = evidence

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "platform": self.platform,
            "phase": self.phase,
            "classification": self.classification,
            "retryable": self.retryable,
            "message": str(self),
            "credential_source": self.credential_source,
            "evidence": self.evidence,
        }


class AuthRejectedError(AdapterError):
    """The platform rejected the active session."""

    def __init__(
        self,
        platform: str,
        message: str,
        evidence: str = "",
        *,
        phase: str = "search",
    ) -> None:
        super().__init__(
            platform=platform,
            phase=phase,
            classification="auth_rejected",
            retryable=False,
            message=message,
            credential_source="",
            evidence=evidence,
        )


class BrowserBusyError(AdapterError):
    """The serialized browser session was not available before the deadline."""

    def __init__(self, platform: str) -> None:
        super().__init__(
            platform=platform,
            phase="auth_probe",
            classification="busy",
            retryable=True,
            message="platform browser busy",
            credential_source="",
        )
