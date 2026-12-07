"""Capacity checks at HA file I/O, sharing the generated process policy."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import importlib
import importlib.util
import json
import logging.handlers
import os
from pathlib import Path
import tempfile
import sys
from typing import Any

from .storage_capacity import DEFAULT_ADMISSION, StorageCapacityError, WriteClass

_STORE_CLASS = ContextVar("ha_store_write_class", default=WriteClass.NORMAL)
_STORE_CONFIRMATION = ContextVar("ha_store_confirmation", default=None)
_FILE_OVERHEAD = 4096


@contextmanager
def ha_store_write_scope(write_class: str):
    """Only a verified existing replay operation may assign result priority."""
    token = _STORE_CLASS.set(WriteClass(write_class))
    try:
        yield
    finally:
        _STORE_CLASS.reset(token)


def atomic_write_bytes(path: str, body: bytes) -> None:
    """Preserve the previous file until a complete same-directory replacement."""
    target = Path(path)
    with DEFAULT_ADMISSION.reserve(target, len(body) + _FILE_OVERHEAD) as lease:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                for offset in range(0, len(body), 1024 * 1024):
                    lease.recheck(len(body) - offset + _FILE_OVERHEAD)
                    stream.write(body[offset:offset + 1024 * 1024])
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            primary = sys.exception()
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass  # Successful replace consumed only this invocation's temporary.
            except OSError:
                if primary is None:
                    raise
                primary.add_note("backup_temporary_cleanup_failed")


class CapacityTimedRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """Only this file sink pauses; rejection accounting never logs to itself."""
    def __init__(self, *args, **kwargs):
        kwargs["delay"] = True
        super().__init__(*args, **kwargs)
        self.capacity_deferred = 0

    def emit(self, record):
        try:
            encoded = (self.format(record) + self.terminator).encode(self.encoding or "utf-8", errors="backslashreplace")
            with DEFAULT_ADMISSION.reserve(self.baseFilename, len(encoded) + _FILE_OVERHEAD):
                super().emit(record)
        except StorageCapacityError:
            self.capacity_deferred += 1
        except Exception:
            self.handleError(record)  # Match logging.Handler's observable formatting/I/O boundary.

    def _open(self):
        Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
        return super()._open()


def _atomic_replace_prepared(path: str, _mode: str, body: str | bytes) -> None:
    """Fallback atomic writer when HA Store lacks both _io._write and _write_prepared_data."""
    raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except OSError as exc:
        raise RuntimeError("ha_store_write_unconfirmed") from exc
    finally:
        primary = sys.exception()
        if os.path.exists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                if primary is None:
                    raise
                primary.add_note("store_temporary_cleanup_failed")


def _prepare_store_data(store: Any, data: dict[str, Any], *, prefer_store_prepare: bool) -> tuple[str, str | bytes]:
    """Serialize HA Store envelope across HA 2024/2025, 2026.10.x, and 2026.11+ (_io)."""
    if "data_func" in data:
        data["data"] = data.pop("data_func")()
    prepare = getattr(store, "_prepare_data", None) if prefer_store_prepare else None
    if callable(prepare):
        return prepare(data)
    ha_json = sys.modules.get("homeassistant.helpers.json")
    if ha_json is None and importlib.util.find_spec("homeassistant.helpers.json") is not None:
        ha_json = importlib.import_module("homeassistant.helpers.json")
    prepare_save_json = getattr(ha_json, "prepare_save_json", None)
    if callable(prepare_save_json):
        return prepare_save_json(data, encoder=getattr(store, "_encoder", None))
    return "w", json.dumps(data, cls=getattr(store, "_encoder", None), ensure_ascii=False)


def _resolve_store_writer(store: Any, base_cls: type[Any]):
    """Bind the underlying synchronous file writer matching the running HA Core version."""
    store_io = getattr(store, "_io", None)
    io_write = getattr(store_io, "_write", None)
    if callable(io_write):
        return io_write
    prepared_write = getattr(base_cls, "_write_prepared_data", None)
    if callable(prepared_write):
        return lambda mode, body: prepared_write(store, mode, body)
    return lambda mode, body: _atomic_replace_prepared(store.path, mode, body)


def _write_capacity_store(owner, writer, mode, body, category, confirmation) -> None:
    """Guard encoded bytes in the executor using the caller's captured scope."""
    ha_file = sys.modules.get("homeassistant.util.file")
    if ha_file is None and importlib.util.find_spec("homeassistant.util.file") is not None:
        ha_file = importlib.import_module("homeassistant.util.file")
    write_error = getattr(ha_file, "WriteError", OSError)
    size = len(body.encode("utf-8")) if isinstance(body, str) else len(body)
    with DEFAULT_ADMISSION.reserve(owner.path, size + _FILE_OVERHEAD, write_class=category):
        try:
            writer(mode, body)
        except write_error as exc:
            # Store normally logs WriteError and returns; critical callers must
            # observe that this document did not reach the file.
            raise RuntimeError("ha_store_write_unconfirmed") from exc
        if confirmation is not None and confirmation["owner"] is owner:
            confirmation["written"] = True


def create_capacity_store(hass, version: int, key: str):
    """Use HA's envelope and atomic writer, with checks at actual file I/O."""
    from homeassistant.helpers.storage import Store

    class CapacityStore(Store):
        def __init__(self):
            super().__init__(hass, version, key, atomic_writes=True)

        async def _async_write_data(self, *args):
            # Support both modern _async_write_data(data) and legacy _async_write_data(path, data),
            # as well as HA 2026.10.x (_write_prepared_data), 2026.11+ (_io._write), and fallback.
            if len(args) not in (1, 2):
                raise TypeError(f"_async_write_data expected 1 or 2 arguments, got {len(args)}")
            data = args[-1]
            has_io = callable(getattr(getattr(self, "_io", None), "_write", None))
            mode, body = _prepare_store_data(self, data, prefer_store_prepare=has_io)
            writer = _resolve_store_writer(self, Store)
            await self.hass.async_add_executor_job(
                _write_capacity_store, self, writer,
                mode, body, _STORE_CLASS.get(), _STORE_CONFIRMATION.get())

        async def async_save(self, data):
            confirmation = {"owner": self, "written": False}
            token = _STORE_CONFIRMATION.set(confirmation)
            try:
                await super().async_save(data)
                if self._data is not None:
                    # Stopping normally defers async_save until final-write.
                    await self._async_handle_write_data()
                if not confirmation["written"]:
                    raise RuntimeError("ha_store_write_unconfirmed")
            finally:
                _STORE_CONFIRMATION.reset(token)

    return CapacityStore()
