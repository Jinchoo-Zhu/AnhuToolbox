# -*- coding: utf-8 -*-
"""Lifecycle helpers shared by remote-operation QThread workers."""


def worker_is_alive(worker):
    """Return whether the worker's underlying C++ QObject still exists."""
    if worker is None:
        return False
    try:
        worker.objectName()
    except (AttributeError, RuntimeError):
        return False
    return True


def worker_is_running(worker):
    """Return whether a PySide worker still exists and is running."""
    if not worker_is_alive(worker):
        return False
    try:
        return bool(worker.isRunning())
    except RuntimeError:
        # A queued deleteLater() may run before the owner removes its Python
        # reference. The C++ thread is already gone in that case.
        return False


def request_worker_stop(worker):
    """Ask a live worker to stop without touching a deleted QObject."""
    if not worker_is_running(worker):
        return False
    try:
        worker.force_stop()
    except RuntimeError:
        return False
    return True


def delete_worker_later(worker):
    """Schedule deletion only while the underlying QObject still exists."""
    if not worker_is_alive(worker):
        return
    try:
        if worker.isRunning():
            return
        worker.deleteLater()
    except RuntimeError:
        pass


def stop_worker(worker, *, graceful_ms=0):
    """Request a safe stop and only delete the thread after it has exited.

    QThread.terminate() is intentionally never used: these workers own TLS,
    SQLite and temporary-file cleanup, so killing a Python thread can leave
    credentials, databases or remote files in an inconsistent state.
    """
    if not worker_is_alive(worker):
        return True
    if not worker_is_running(worker):
        delete_worker_later(worker)
        return True
    if not request_worker_stop(worker):
        return True
    if graceful_ms:
        try:
            stopped = worker.wait(int(graceful_ms))
        except RuntimeError:
            stopped = True
    else:
        stopped = not worker_is_running(worker)
    if stopped:
        delete_worker_later(worker)
        return True
    return False


__all__ = [
    "delete_worker_later",
    "request_worker_stop",
    "stop_worker",
    "worker_is_alive",
    "worker_is_running",
]
