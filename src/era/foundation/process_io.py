"""Bounded writes and cleanup for privately owned stdio subprocesses."""

from collections.abc import Callable
from contextlib import ExitStack, suppress
from concurrent.futures import Future
import subprocess
import threading


def write_frame(process: subprocess.Popen[bytes], data: bytes, check: Callable[[], None]) -> None:
    """Keep the caller's cancellation checks running even when the child stops reading."""
    check()
    stream = process.stdin
    if stream is None:
        raise BrokenPipeError("missing_child_stdin")
    completed: Future[None] = Future()

    def write() -> None:
        try:
            if stream.write(data) != len(data):
                raise BrokenPipeError("incomplete_child_write")
            stream.flush()
        except BaseException as exc:
            completed.set_exception(exc)
        else:
            completed.set_result(None)

    writer = threading.Thread(target=write, name="era-stdio-write", daemon=True)
    writer.start()
    try:
        while writer.is_alive():
            writer.join(timeout=0.05)
            check()
        completed.result()
    except BaseException:
        # A partial JSON frame cannot be retried or followed by another request.
        # Closing buffered stdin first could deadlock on the writer's stream lock.
        if writer.is_alive():
            with suppress(OSError):
                process.kill()
            writer.join(timeout=2)
        raise


def stop_child(process: subprocess.Popen[bytes], *, grace: float, readers: tuple[threading.Thread, ...] = ()) -> bool:
    """Reap the child, close every pipe and join started readers, including during failed startup."""
    with ExitStack() as cleanup:
        for thread in readers:
            if thread.ident is not None:
                cleanup.callback(thread.join, timeout=2)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                cleanup.callback(stream.close)
        if process.stdin is not None:
            with suppress(OSError, ValueError):
                process.stdin.close()
        try:
            process.wait(timeout=grace)
            return False
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            return True
