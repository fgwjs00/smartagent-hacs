"""Read completed HA task outcomes and report safe, correlated diagnostics."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TaskCompletion:
    cancelled: bool = False
    error: BaseException | None = None
    phase: str = "result"


def read_task_completion(task: Any) -> TaskCompletion:
    try:
        if hasattr(task, "cancelled") and task.cancelled():
            return TaskCompletion(cancelled=True)
        error = task.exception()
    except asyncio.CancelledError:
        return TaskCompletion(cancelled=True)
    except Exception as exc:
        return TaskCompletion(error=exc, phase="read_result")
    return TaskCompletion(error=error)


def _format_task_completion(task: Any, completion: TaskCompletion, *, operation: str) -> str:
    code = "task_cancelled" if completion.cancelled else "background_task_failed"
    state = "cancelled" if completion.cancelled else "failed"
    if completion.phase == "create":
        code, state = "task_create_failed", "create failed"
    elif completion.phase == "observe":
        code, state = "task_observer_failed", "observer failed"
    exception_type = "CancelledError" if completion.cancelled else type(completion.error).__name__
    return (f"{operation} task {state}: {code} operation={operation} task_id={id(task):x} "
            f"phase={completion.phase} exception_type={exception_type}")


def _emit_task_system_log(
    task: Any, message: str, *, logger: logging.Logger, operation: str,
    system_log: Callable[..., None] | None, system_level: str,
) -> None:
    if not callable(system_log):
        return
    try:
        system_log(system_level, message)
    except Exception as exc:
        logger.warning("task_log_failed operation=%s task_id=%x phase=system_log exception_type=%s",
                       operation, id(task), type(exc).__name__)


def report_task_completion(
    task: Any, completion: TaskCompletion, *, logger: logging.Logger, operation: str,
    system_log: Callable[..., None] | None = None, system_level: str = "WARN",
) -> str:
    message = _format_task_completion(task, completion, operation=operation)
    logger.warning(message)
    _emit_task_system_log(task, message, logger=logger, operation=operation,
                          system_log=system_log, system_level=system_level)
    return message


def create_ha_task(
    factory: Callable[[Any], Any], coro: Any, *, logger: logging.Logger, operation: str,
    system_log: Callable[..., None] | None = None, system_level: str = "WARN",
) -> Any:
    """Close rejected coroutine objects even on cancellation, then propagate."""
    try:
        return factory(coro)
    except BaseException:
        try:
            close = getattr(coro, "close", None)
            if callable(close):
                close()
        except Exception as exc:
            report_task_completion(coro, TaskCompletion(error=exc, phase="close_coroutine"),
                                   logger=logger, operation=operation,
                                   system_log=system_log, system_level=system_level)
        raise


def observe_ha_task(
    task: Any, callback: Callable[[Any], None], *, logger: logging.Logger, operation: str,
    system_log: Callable[..., None] | None = None,
) -> Any:
    """Report observer failure without cancelling or retrying an admitted task."""
    try:
        task.add_done_callback(callback)
    except Exception as exc:
        report_task_completion(task, TaskCompletion(error=exc, phase="observe"),
                               logger=logger, operation=operation, system_log=system_log)
    return task


def attach_optional_task_observer(
    task: Any, *, logger: logging.Logger, operation: str,
    system_log: Callable[..., None] | None = None, system_level: str = "WARN",
) -> Any:
    """Retrieve terminal task failures when the host returns a real Task/Future."""
    if task is None or not hasattr(task, "add_done_callback"):
        return task

    def _on_done(done: Any) -> None:
        completion = read_task_completion(done)
        if completion.cancelled or completion.error is None:
            return
        report_task_completion(done, completion, logger=logger, operation=operation,
                               system_log=system_log, system_level=system_level)

    return observe_ha_task(task, _on_done, logger=logger, operation=operation, system_log=system_log)


def spawn_observed_ha_task(
    factory: Callable[..., Any], coro: Any, *, logger: logging.Logger, operation: str,
    name: str | None = None, system_log: Callable[..., None] | None = None,
    system_level: str = "WARN",
) -> Any | None:
    """Create an HA task safely (closing rejected coroutines) and observe failures."""

    def _submit(target: Any) -> Any:
        if name is None:
            return factory(target)
        try:
            return factory(target, name)
        except TypeError:
            logger.debug("[%s] async_create_task rejected task name; retrying unnamed", operation)
            return factory(target)

    try:
        task = create_ha_task(_submit, coro, logger=logger, operation=operation,
                              system_log=system_log, system_level=system_level)
    except Exception as exc:
        message = _format_task_completion(coro, TaskCompletion(error=exc, phase="create"), operation=operation)
        logger.warning(message)
        _emit_task_system_log(coro, message, logger=logger, operation=operation,
                              system_log=system_log, system_level=system_level)
        return None
    return attach_optional_task_observer(task, logger=logger, operation=operation,
                                         system_log=system_log, system_level=system_level)
