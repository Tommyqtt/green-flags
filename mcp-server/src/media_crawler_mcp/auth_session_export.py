"""Secure, durable QR session-cookie export for POSIX filesystems."""

from __future__ import annotations

import hashlib
import os
import stat
import uuid
from pathlib import Path


class SessionExportError(RuntimeError):
    """A session export failed without exposing the cookie."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SessionExport:
    """An exported cookie that may be committed or rolled back after validation."""

    def __init__(
        self,
        final_path: Path,
        auth_dir: Path,
        backup_published: bool,
        backup_hash: str | None,
    ) -> None:
        self.final_path = final_path
        self.auth_dir = auth_dir
        self.backup_path = final_path.with_name(f"{final_path.name}.bak")
        self.backup_published = backup_published
        self.backup_hash = backup_hash
        self._finished = False

    def commit(self) -> None:
        """Finish the export, removing this transaction's backup."""
        if self._finished:
            return
        try:
            self.backup_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._finished = True

    def rollback(self) -> None:
        """Restore only a backup created by this export transaction."""
        if self._finished:
            return
        try:
            if self.backup_published:
                os.replace(self.backup_path, self.final_path)
                _fsync_directory(self.auth_dir)
                if self.backup_hash is None or _sha256_file(self.final_path) != self.backup_hash:
                    raise OSError("restored session hash did not match backup")
            else:
                self.final_path.unlink(missing_ok=True)
                _fsync_directory(self.auth_dir)
        except OSError as exc:
            raise SessionExportError("export_rollback_failed", "could not restore prior session") from exc
        finally:
            self._finished = True


def export_session_cookie(repo_root: Path, platform: str, cookie: str) -> SessionExport:
    """Atomically export *cookie* and retain rollback state until validation succeeds."""
    if not cookie.strip():
        raise SessionExportError("empty_session_cookie", "QR login did not produce a session cookie")
    if not platform or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for char in platform):
        raise SessionExportError("invalid_platform", "invalid platform name")

    auth_dir = _trusted_auth_directory(repo_root.resolve())
    final_path = auth_dir / f"{platform}_session.cookie"
    backup_path = final_path.with_name(f"{final_path.name}.bak")
    _validate_regular_path(final_path, "session_path")
    _validate_regular_path(backup_path, "stale_bak_unsafe")

    prior_final = final_path.exists()
    backup_published = False
    backup_hash: str | None = None
    export_id = uuid.uuid4().hex

    if prior_final:
        prior_bytes = _read_regular_file(final_path)
        backup_hash = hashlib.sha256(prior_bytes).hexdigest()
        backup_temp = _write_temp(auth_dir, f".{final_path.name}.{export_id}.bak.", prior_bytes)
        try:
            os.replace(backup_temp, backup_path)
            _fsync_directory(auth_dir)
            backup_published = True
        except OSError:
            _unlink_quietly(backup_temp)
            raise
    elif backup_path.exists():
        _remove_orphan_backup(backup_path)

    write_temp = _write_temp(auth_dir, f".{final_path.name}.{export_id}.tmp.", cookie.strip().encode())
    transaction = SessionExport(final_path, auth_dir, backup_published, backup_hash)
    try:
        os.replace(write_temp, final_path)
    except OSError as exc:
        _unlink_quietly(write_temp)
        raise SessionExportError("session_export_failed", "could not publish session cookie") from exc
    try:
        _fsync_directory(auth_dir)
        if _sha256_file(final_path) != hashlib.sha256(cookie.strip().encode()).hexdigest():
            raise SessionExportError("export_readback_failed", "session export verification failed")
    except Exception:
        transaction.rollback()
        raise

    return transaction


def _trusted_auth_directory(repo_root: Path) -> Path:
    _validate_directory(repo_root, "repo_root")
    data_dir = repo_root / "data"
    auth_dir = data_dir / "auth"
    _mkdir_trusted(data_dir)
    _mkdir_trusted(auth_dir)
    return auth_dir


def _mkdir_trusted(path: Path) -> None:
    if path.exists() or path.is_symlink():
        _validate_directory(path, "export_dir_unsafe")
        return
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        _validate_directory(path, "export_dir_unsafe")
        return
    except OSError as exc:
        raise SessionExportError("export_dir_unsafe", "could not create session directory") from exc
    _validate_directory(path, "export_dir_unsafe")


def _validate_directory(path: Path, code: str) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise SessionExportError("export_dir_unsafe", "session directory is unavailable") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise SessionExportError("export_dir_unsafe", "session directory is not a trusted directory")
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise SessionExportError("export_dir_unsafe", "session directory has unsafe ownership or permissions")


def _validate_regular_path(path: Path, code: str) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SessionExportError(code, "could not inspect session file") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SessionExportError(code, "session path is not a regular file")
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise SessionExportError(code, "session file has unsafe ownership or permissions")


def _remove_orphan_backup(backup_path: Path) -> None:
    _validate_regular_path(backup_path, "stale_bak_unsafe")
    try:
        backup_path.unlink()
    except OSError as exc:
        raise SessionExportError("stale_bak_unsafe", "could not remove stale session backup") from exc


def _read_regular_file(path: Path) -> bytes:
    _validate_regular_path(path, "session_path")
    return path.read_bytes()


def _write_temp(directory: Path, prefix: str, data: bytes) -> Path:
    fd, raw_path = _open_exclusive_temp(directory, prefix)
    path = Path(raw_path)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        _unlink_quietly(path)
        raise
    return path


def _open_exclusive_temp(directory: Path, prefix: str) -> tuple[int, str]:
    for _ in range(10):
        path = directory / f"{prefix}{uuid.uuid4().hex}"
        try:
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), str(path)
        except FileExistsError:
            continue
        except OSError as exc:
            raise SessionExportError("session_export_failed", "could not create session export") from exc
    raise SessionExportError("session_export_failed", "could not allocate session export")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(_read_regular_file(path)).hexdigest()


def _fsync_directory(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise SessionExportError("session_export_failed", "could not durably publish session") from exc


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
