"""Persisted research authorization, sealed commands, and dispatch CAS."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from greenflags.routing.models import RouteDecision, RoutingAction
from greenflags.storage.research_workspace import ResearchWorkspaceStore


class GrantValidationError(ValueError):
    pass


class DispatchStatus(StrEnum):
    PENDING = "pending"
    DISPATCHING = "dispatching"
    COMPLETED = "completed"
    UNCERTAIN = "uncertain"
    AUTH_REQUIRED = "auth_required"


@dataclass(frozen=True)
class ChatPolicyGrant:
    grant_id: str
    opaque_token: str
    decision_id: str
    route_key: str = ""
    entrypoint: Literal["chat"] = "chat"


@dataclass(frozen=True)
class ExplicitInvocationGrant:
    grant_id: str
    opaque_token: str
    invocation_id: str
    entrypoint: Literal["cli", "eval"]


_COMMAND_SEAL = object()


@dataclass(frozen=True, slots=True, init=False)
class AuthorizedResearchCommand:
    decision_key: str
    run_id: str
    session_id: str
    topic_id: str
    concrete_subject: str
    entrypoint: str
    scope: str
    _seal: object

    def __init__(
        self,
        *,
        run_id: str,
        session_id: str,
        topic_id: str,
        concrete_subject: str,
        entrypoint: str,
        decision_key: str = "",
        scope: str = "",
        _seal: object | None = None,
    ) -> None:
        if _seal is not _COMMAND_SEAL:
            raise GrantValidationError("AuthorizedResearchCommand is facade-only")
        object.__setattr__(self, "decision_key", decision_key)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "session_id", session_id)
        object.__setattr__(self, "topic_id", topic_id)
        object.__setattr__(self, "concrete_subject", concrete_subject)
        object.__setattr__(self, "entrypoint", entrypoint)
        object.__setattr__(self, "scope", scope)
        object.__setattr__(self, "_seal", _COMMAND_SEAL)


@dataclass(frozen=True)
class ResearchDispatch:
    decision_key: str
    run_id: str
    status: DispatchStatus
    version: int
    error: str | None = None


@dataclass(frozen=True)
class DispatchClaim:
    dispatch: ResearchDispatch
    claimed: bool


class ResearchEntryRepository:
    def __init__(self, workspace: ResearchWorkspaceStore) -> None:
        self.workspace = workspace

    async def init(self) -> None:
        await self.workspace.init()
        async with self.workspace.connect() as db:
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_route_decisions_v2 (
                    route_key TEXT PRIMARY KEY,
                    decision_id TEXT NOT NULL,
                    origin_session_id TEXT NOT NULL,
                    source_turn_id TEXT NOT NULL,
                    decision_phase TEXT NOT NULL,
                    router_version TEXT NOT NULL,
                    action TEXT NOT NULL,
                    selected_session_id TEXT NOT NULL,
                    selected_topic_id TEXT NOT NULL,
                    concrete_subject TEXT NOT NULL,
                    correlation_id TEXT,
                    correlation_status TEXT,
                    decision_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(origin_session_id, source_turn_id, decision_phase)
                );

                CREATE TABLE IF NOT EXISTS research_grant_issuance (
                    grant_id TEXT PRIMARY KEY,
                    grant_type TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    decision_id TEXT,
                    caller TEXT NOT NULL,
                    invocation_id TEXT,
                    session_id TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    concrete_subject TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    router_version TEXT,
                    correlation_id TEXT,
                    issued_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS research_explicit_invocations (
                    invocation_key TEXT PRIMARY KEY,
                    caller TEXT NOT NULL,
                    invocation_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    concrete_subject TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(caller, invocation_id)
                );

                CREATE TABLE IF NOT EXISTS research_dispatch (
                    decision_key TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            await db.commit()

    async def persist_explicit_invocation(
        self,
        *,
        caller: str,
        invocation_id: str,
        session_id: str,
        topic_id: str,
        concrete_subject: str,
        scope: str,
    ) -> str:
        await self.init()
        invocation_key = _explicit_key(caller, invocation_id)
        expected = (
            invocation_key,
            caller,
            invocation_id,
            session_id,
            topic_id,
            concrete_subject,
            scope,
        )
        async with self.workspace.connect() as db:
            await db.execute(
                """
                INSERT OR IGNORE INTO research_explicit_invocations(
                    invocation_key, caller, invocation_id, session_id, topic_id,
                    concrete_subject, scope, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*expected, _now()),
            )
            rows = await db.execute_fetchall(
                """
                SELECT invocation_key, caller, invocation_id, session_id, topic_id,
                       concrete_subject, scope
                FROM research_explicit_invocations
                WHERE caller=? AND invocation_id=?
                """,
                (caller, invocation_id),
            )
            await db.commit()
        if not rows or tuple(rows[0]) != expected:
            raise GrantValidationError("explicit invocation scope is immutable")
        return invocation_key

    async def persist_route_decision(
        self,
        *,
        decision: RouteDecision,
        origin_session_id: str,
        source_turn_id: str,
        decision_phase: str,
        selected_session_id: str,
        selected_topic_id: str,
        concrete_subject: str,
        correlation_id: str | None,
        correlation_status: str | None,
    ) -> None:
        await self.init()
        if not all((origin_session_id, source_turn_id, selected_session_id, selected_topic_id, concrete_subject)):
            raise GrantValidationError("persisted research decision requires complete scope")
        if (
            decision.action is RoutingAction.RUN_RESEARCH
            and decision.selected_subject != concrete_subject
        ):
            raise GrantValidationError("research decision requires its selected concrete subject")
        payload = decision.model_dump(mode="json")
        now = _now()
        async with self.workspace.connect() as db:
            await db.execute(
                """
                INSERT OR IGNORE INTO research_route_decisions_v2(
                    route_key, decision_id, origin_session_id, source_turn_id, decision_phase,
                    router_version, action, selected_session_id, selected_topic_id,
                    concrete_subject, correlation_id, correlation_status,
                    decision_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _route_key(origin_session_id, source_turn_id, decision_phase),
                    decision.decision_id,
                    origin_session_id,
                    source_turn_id,
                    decision_phase,
                    decision.router_version,
                    decision.action.value,
                    selected_session_id,
                    selected_topic_id,
                    concrete_subject,
                    correlation_id,
                    correlation_status,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
            await db.commit()

    async def decision_by_identity(
        self,
        origin_session_id: str,
        source_turn_id: str,
        decision_phase: str,
    ) -> dict[str, object] | None:
        return await self.decision_by_key(
            _route_key(origin_session_id, source_turn_id, decision_phase)
        )

    async def explicit_invocation(
        self,
        caller: str,
        invocation_id: str,
    ) -> dict[str, object] | None:
        await self.init()
        async with self.workspace.connect() as db:
            rows = await db.execute_fetchall(
                """
                SELECT invocation_key, caller, invocation_id, session_id, topic_id,
                       concrete_subject, scope
                FROM research_explicit_invocations
                WHERE caller=? AND invocation_id=?
                """,
                (caller, invocation_id),
            )
        if not rows:
            return None
        keys = (
            "invocation_key",
            "caller",
            "invocation_id",
            "session_id",
            "topic_id",
            "concrete_subject",
            "scope",
        )
        return dict(zip(keys, rows[0], strict=True))

    async def decision_by_key(self, route_key: str) -> dict[str, object] | None:
        await self.init()
        async with self.workspace.connect() as db:
            rows = await db.execute_fetchall(
                """
                SELECT route_key, decision_id, origin_session_id, source_turn_id, decision_phase,
                       router_version, action, selected_session_id, selected_topic_id,
                       concrete_subject, correlation_id, correlation_status
                FROM research_route_decisions_v2 WHERE route_key=?
                """,
                (route_key,),
            )
        if not rows:
            return None
        row = rows[0]
        keys = (
            "route_key", "decision_id", "origin_session_id", "source_turn_id", "decision_phase",
            "router_version", "action", "selected_session_id", "selected_topic_id",
            "concrete_subject", "correlation_id", "correlation_status",
        )
        return dict(zip(keys, row, strict=True))

    async def issue(
        self,
        *,
        grant_type: str,
        decision_id: str | None,
        caller: str,
        invocation_id: str | None,
        session_id: str,
        topic_id: str,
        concrete_subject: str,
        scope: str,
        router_version: str | None,
        correlation_id: str | None,
    ) -> tuple[str, str]:
        await self.init()
        grant_id = secrets.token_urlsafe(18)
        token = secrets.token_urlsafe(32)
        async with self.workspace.connect() as db:
            await db.execute(
                """
                INSERT INTO research_grant_issuance(
                    grant_id, grant_type, token_hash, decision_id, caller,
                    invocation_id, session_id, topic_id, concrete_subject,
                    scope, router_version, correlation_id, issued_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    grant_id, grant_type, _hash(token), decision_id, caller,
                    invocation_id, session_id, topic_id, concrete_subject, scope,
                    router_version, correlation_id, _now(),
                ),
            )
            await db.commit()
        return grant_id, token

    async def issuance(self, grant_id: str) -> dict[str, object] | None:
        await self.init()
        async with self.workspace.connect() as db:
            rows = await db.execute_fetchall(
                """
                SELECT grant_id, grant_type, token_hash, decision_id, caller,
                       invocation_id, session_id, topic_id, concrete_subject,
                       scope, router_version, correlation_id
                FROM research_grant_issuance WHERE grant_id=?
                """,
                (grant_id,),
            )
        if not rows:
            return None
        keys = (
            "grant_id", "grant_type", "token_hash", "decision_id", "caller",
            "invocation_id", "session_id", "topic_id", "concrete_subject",
            "scope", "router_version", "correlation_id",
        )
        return dict(zip(keys, rows[0], strict=True))

    async def binding(self, decision_key: str) -> ResearchDispatch:
        await self.init()
        now = _now()
        async with self.workspace.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            rows = await db.execute_fetchall(
                "SELECT decision_key, run_id, status, version, error FROM research_dispatch WHERE decision_key=?",
                (decision_key,),
            )
            if not rows:
                await db.execute(
                    """
                    INSERT INTO research_dispatch(
                        decision_key, run_id, status, version, created_at, updated_at
                    ) VALUES (?, ?, 'pending', 1, ?, ?)
                    """,
                    (decision_key, f"run-{secrets.token_hex(12)}", now, now),
                )
                await db.commit()
            else:
                await db.rollback()
        result = await self.dispatch(decision_key)
        if result is None:  # pragma: no cover
            raise RuntimeError("dispatch binding disappeared")
        return result

    async def dispatch(self, decision_key: str) -> ResearchDispatch | None:
        await self.init()
        async with self.workspace.connect() as db:
            rows = await db.execute_fetchall(
                "SELECT decision_key, run_id, status, version, error FROM research_dispatch WHERE decision_key=?",
                (decision_key,),
            )
        return _dispatch(rows[0]) if rows else None

    async def claim(self, decision_key: str) -> DispatchClaim:
        current = await self.dispatch(decision_key)
        if current is None:
            raise KeyError(decision_key)
        async with self.workspace.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                UPDATE research_dispatch SET status='dispatching', version=?, updated_at=?
                WHERE decision_key=? AND status='pending' AND version=?
                """,
                (current.version + 1, _now(), decision_key, current.version),
            )
            if cursor.rowcount == 1:
                await db.commit()
            else:
                await db.rollback()
        reloaded = await self.dispatch(decision_key)
        if reloaded is None:  # pragma: no cover
            raise RuntimeError("dispatch disappeared")
        return DispatchClaim(reloaded, cursor.rowcount == 1)

    async def transition(
        self,
        decision_key: str,
        *,
        expected: DispatchStatus,
        target: DispatchStatus,
        error: str | None = None,
    ) -> ResearchDispatch:
        current = await self.dispatch(decision_key)
        if current is None:
            raise KeyError(decision_key)
        async with self.workspace.connect() as db:
            cursor = await db.execute(
                """
                UPDATE research_dispatch SET status=?, version=?, error=?, updated_at=?
                WHERE decision_key=? AND status=? AND version=?
                """,
                (
                    target.value, current.version + 1, error, _now(), decision_key,
                    expected.value, current.version,
                ),
            )
            if cursor.rowcount == 1:
                await db.commit()
            else:
                await db.rollback()
                raise GrantValidationError(
                    f"dispatch is no longer {expected.value}; terminal transition lost CAS"
                )
        reloaded = await self.dispatch(decision_key)
        if reloaded is None:  # pragma: no cover
            raise RuntimeError("dispatch disappeared")
        return reloaded


class ChatPolicyGrantFactory:
    def __init__(self, repository: ResearchEntryRepository) -> None:
        self.repository = repository

    async def issue(self, **expected: object) -> ChatPolicyGrant:
        decision_id = str(expected["decision_id"])
        decision_phase = str(expected.get("decision_phase", "initial"))
        record = await self.repository.decision_by_identity(
            str(expected["origin_session_id"]),
            str(expected["source_turn_id"]),
            decision_phase,
        )
        if (
            record is None
            or record["decision_id"] != decision_id
            or record["action"] != RoutingAction.RUN_RESEARCH.value
        ):
            raise GrantValidationError("decision is not persisted run_research")
        checks = {
            "origin_session_id": expected["origin_session_id"],
            "source_turn_id": expected["source_turn_id"],
            "selected_session_id": expected["selected_session_id"],
            "selected_topic_id": expected["selected_topic_id"],
            "concrete_subject": expected["concrete_subject"],
            "router_version": expected["router_version"],
            "correlation_id": expected["correlation_id"],
        }
        if any(record[key] != value for key, value in checks.items()):
            raise GrantValidationError("grant scope does not match persisted decision")
        if record["correlation_id"] is not None and record["correlation_status"] != "consumed":
            raise GrantValidationError("research correlation is not consumed")
        grant_id, token = await self.repository.issue(
            grant_type="chat",
            decision_id=str(record["route_key"]),
            caller="chat",
            invocation_id=None,
            session_id=str(record["selected_session_id"]),
            topic_id=str(record["selected_topic_id"]),
            concrete_subject=str(record["concrete_subject"]),
            scope=str(record["decision_phase"]),
            router_version=str(record["router_version"]),
            correlation_id=record["correlation_id"] if isinstance(record["correlation_id"], str) else None,
        )
        return ChatPolicyGrant(grant_id, token, decision_id, str(record["route_key"]))


class ExplicitInvocationGrantFactory:
    def __init__(self, repository: ResearchEntryRepository) -> None:
        self.repository = repository

    async def issue(
        self,
        *,
        caller: str,
        invocation_id: str,
        concrete_subject: str,
        session_id: str,
        topic_id: str,
        scope: str,
    ) -> ExplicitInvocationGrant:
        if caller not in {"cli", "eval"} or not all(
            (invocation_id.strip(), concrete_subject.strip(), session_id.strip(), topic_id.strip(), scope.strip())
        ):
            raise GrantValidationError("explicit invocation scope is invalid")
        await self.repository.persist_explicit_invocation(
            caller=caller,
            invocation_id=invocation_id,
            session_id=session_id,
            topic_id=topic_id,
            concrete_subject=concrete_subject,
            scope=scope,
        )
        grant_id, token = await self.repository.issue(
            grant_type="explicit",
            decision_id=None,
            caller=caller,
            invocation_id=invocation_id,
            session_id=session_id,
            topic_id=topic_id,
            concrete_subject=concrete_subject,
            scope=scope,
            router_version=None,
            correlation_id=None,
        )
        return ExplicitInvocationGrant(grant_id, token, invocation_id, caller)  # type: ignore[arg-type]


class ResearchEntryFacade:
    def __init__(self, repository: ResearchEntryRepository) -> None:
        self.repository = repository

    async def prepare_chat(self, grant: ChatPolicyGrant) -> AuthorizedResearchCommand:
        if not isinstance(grant, ChatPolicyGrant) or grant.entrypoint != "chat":
            raise GrantValidationError("chat entrypoint requires ChatPolicyGrant")
        issuance = await self._issuance(grant.grant_id, grant.opaque_token, "chat")
        if not grant.route_key or issuance["decision_id"] != grant.route_key:
            raise GrantValidationError("grant decision mismatch")
        decision = await self.repository.decision_by_key(grant.route_key)
        if (
            decision is None
            or decision["action"] != RoutingAction.RUN_RESEARCH.value
            or grant.decision_id != decision["decision_id"]
        ):
            raise GrantValidationError("persisted decision unavailable")
        issuance_checks = {
            "caller": "chat",
            "invocation_id": None,
            "session_id": decision["selected_session_id"],
            "topic_id": decision["selected_topic_id"],
            "concrete_subject": decision["concrete_subject"],
            "scope": decision["decision_phase"],
            "router_version": decision["router_version"],
            "correlation_id": decision["correlation_id"],
        }
        if any(issuance[key] != value for key, value in issuance_checks.items()):
            raise GrantValidationError("issuance scope differs from persisted decision")
        return await self._command(issuance, grant.route_key, "chat")

    async def prepare_explicit(
        self,
        grant: ExplicitInvocationGrant,
    ) -> AuthorizedResearchCommand:
        if not isinstance(grant, ExplicitInvocationGrant) or grant.entrypoint not in {"cli", "eval"}:
            raise GrantValidationError("explicit entrypoint requires ExplicitInvocationGrant")
        issuance = await self._issuance(grant.grant_id, grant.opaque_token, "explicit")
        if issuance["invocation_id"] != grant.invocation_id or issuance["caller"] != grant.entrypoint:
            raise GrantValidationError("explicit grant mismatch")
        invocation = await self.repository.explicit_invocation(
            grant.entrypoint,
            grant.invocation_id,
        )
        if invocation is None:
            raise GrantValidationError("explicit invocation is missing")
        issuance_checks = {
            "decision_id": None,
            "caller": invocation["caller"],
            "invocation_id": invocation["invocation_id"],
            "session_id": invocation["session_id"],
            "topic_id": invocation["topic_id"],
            "concrete_subject": invocation["concrete_subject"],
            "scope": invocation["scope"],
            "router_version": None,
            "correlation_id": None,
        }
        if any(issuance[key] != value for key, value in issuance_checks.items()):
            raise GrantValidationError("explicit issuance scope differs from invocation")
        decision_key = str(invocation["invocation_key"])
        return await self._command(issuance, decision_key, grant.entrypoint)

    async def claim(self, command: AuthorizedResearchCommand) -> DispatchClaim:
        _require_command(command)
        return await self.repository.claim(command.decision_key)

    async def mark_completed(self, command: AuthorizedResearchCommand) -> ResearchDispatch:
        _require_command(command)
        return await self.repository.transition(
            command.decision_key,
            expected=DispatchStatus.DISPATCHING,
            target=DispatchStatus.COMPLETED,
        )

    async def mark_uncertain(
        self,
        command: AuthorizedResearchCommand,
        error: str,
    ) -> ResearchDispatch:
        _require_command(command)
        return await self.repository.transition(
            command.decision_key,
            expected=DispatchStatus.DISPATCHING,
            target=DispatchStatus.UNCERTAIN,
            error=error,
        )

    async def mark_auth_required(
        self,
        command: AuthorizedResearchCommand,
        error: str,
    ) -> ResearchDispatch:
        _require_command(command)
        return await self.repository.transition(
            command.decision_key,
            expected=DispatchStatus.DISPATCHING,
            target=DispatchStatus.AUTH_REQUIRED,
            error=error,
        )

    async def _issuance(self, grant_id: str, token: str, grant_type: str) -> dict[str, object]:
        issuance = await self.repository.issuance(grant_id)
        if (
            issuance is None
            or issuance["grant_type"] != grant_type
            or issuance["token_hash"] != _hash(token)
        ):
            raise GrantValidationError("grant issuance is missing or forged")
        return issuance

    async def _command(
        self,
        issuance: dict[str, object],
        decision_key: str,
        entrypoint: str,
    ) -> AuthorizedResearchCommand:
        dispatch = await self.repository.binding(decision_key)
        return AuthorizedResearchCommand(
            run_id=dispatch.run_id,
            session_id=str(issuance["session_id"]),
            topic_id=str(issuance["topic_id"]),
            concrete_subject=str(issuance["concrete_subject"]),
            entrypoint=entrypoint,
            decision_key=decision_key,
            scope=str(issuance["scope"]),
            _seal=_COMMAND_SEAL,
        )


def build_research_entry_components() -> tuple[
    ResearchEntryRepository,
    ChatPolicyGrantFactory,
    ExplicitInvocationGrantFactory,
    ResearchEntryFacade,
]:
    repository = ResearchEntryRepository(ResearchWorkspaceStore())
    return (
        repository,
        ChatPolicyGrantFactory(repository),
        ExplicitInvocationGrantFactory(repository),
        ResearchEntryFacade(repository),
    )


def _require_command(command: AuthorizedResearchCommand) -> None:
    if (
        not isinstance(command, AuthorizedResearchCommand)
        or getattr(command, "_seal", None) is not _COMMAND_SEAL
        or command.entrypoint not in {"chat", "cli", "eval"}
        or any(
            not isinstance(value, str) or not value.strip()
            for value in (
                command.decision_key,
                command.run_id,
                command.session_id,
                command.topic_id,
                command.concrete_subject,
                command.scope,
            )
        )
    ):
        raise GrantValidationError("sealed research command required")


def require_authorized_command(command: AuthorizedResearchCommand) -> None:
    _require_command(command)


def _dispatch(row: tuple[object, ...]) -> ResearchDispatch:
    return ResearchDispatch(
        decision_key=str(row[0]),
        run_id=str(row[1]),
        status=DispatchStatus(str(row[2])),
        version=int(str(row[3])),
        error=str(row[4]) if row[4] is not None else None,
    )


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _route_key(origin_session_id: str, source_turn_id: str, decision_phase: str) -> str:
    return _hash(f"{origin_session_id}\x1f{source_turn_id}\x1f{decision_phase}")[:32]


def _explicit_key(caller: str, invocation_id: str) -> str:
    identity = "\x1f".join((caller, invocation_id))
    return f"explicit:{_hash(identity)[:32]}"


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()
