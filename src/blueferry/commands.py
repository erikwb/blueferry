"""Narrow, testable boundary for executing fixed system commands."""
from __future__ import annotations

import os
import selectors

# This module is the one argv-only command boundary and never invokes a shell.
import subprocess  # nosec B404
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress

from blueferry.errors import CommandError

# PIPE_BUF on Linux: one write of this size to a fresh pipe never blocks.
MAX_SPAWN_STDIN_BYTES = 4096


def run_command(
    argv: Sequence[str],
    *,
    timeout: float,
    check: bool = True,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run an argv-only command and normalize launch, timeout, and exit errors.

    ``input_text`` is written to the command's stdin pipe, which is then
    closed. Pass ``""`` to give a command an empty, pollable stdin instead of
    whatever the caller inherited (often ``/dev/null`` under a service).
    """
    command = tuple(str(value) for value in argv)
    if not command or not command[0]:
        raise ValueError("command argv must not be empty")
    try:
        # Values are passed directly as argv, never interpreted as shell text.
        result = subprocess.run(  # nosec B603
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=dict(env) if env is not None else None,
            input=input_text,
        )
    except FileNotFoundError as error:
        raise CommandError(command, f"{command[0]} is not installed") from error
    except subprocess.TimeoutExpired as error:
        raise CommandError(
            command,
            f"{' '.join(command)} timed out after {timeout:g} seconds",
        ) from error

    if check and result.returncode:
        message = result.stderr.strip() or result.stdout.strip()
        raise CommandError(
            command,
            message or f"{' '.join(command)} exited with status {result.returncode}",
            returncode=result.returncode,
        )
    return result


def run_bounded(
    argv: Sequence[str],
    *,
    timeout: float,
    max_output_bytes: int,
    env: Mapping[str, str] | None = None,
) -> str:
    """Run an argv-only command and return its stdout, read up to a limit.

    For tools whose output comes from another device: ``run_command`` would
    buffer whatever they print. Here the command is killed and a
    ``CommandError`` raised as soon as stdout exceeds ``max_output_bytes``,
    the deadline passes, or it exits non-zero. stdin is empty and stderr is
    discarded, so the error text never carries what the tool printed.
    Blocking: call it from a worker thread only.
    """
    command = tuple(str(value) for value in argv)
    if not command or not command[0].startswith("/"):
        raise ValueError("bounded commands need an absolute executable path")
    deadline = time.monotonic() + timeout
    try:
        # Values are passed directly as argv, never interpreted as shell text.
        process = subprocess.Popen(  # nosec B603
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=dict(env) if env is not None else None,
            close_fds=True,
        )
    except OSError as error:
        raise CommandError(command, f"{command[0]} could not be started") from error
    stdout = process.stdout
    if stdout is None:  # pragma: no cover - guaranteed by stdout=PIPE
        process.kill()
        process.wait()
        raise CommandError(command, f"{command[0]} has no output pipe")
    chunks: list[bytes] = []
    size = 0
    failure = ""
    with selectors.DefaultSelector() as selector:
        selector.register(stdout, selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                failure = f"{command[0]} timed out after {timeout:g} seconds"
                break
            if not selector.select(left):
                continue
            chunk = os.read(stdout.fileno(), 4096)
            if not chunk:
                break
            size += len(chunk)
            if size > max_output_bytes:
                failure = f"{command[0]} printed more than {max_output_bytes} bytes"
                break
            chunks.append(chunk)
    if failure:
        process.kill()
    try:
        returncode = process.wait(timeout=max(deadline - time.monotonic(), 0.1))
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        failure = failure or f"{command[0]} timed out after {timeout:g} seconds"
        returncode = None
    finally:
        stdout.close()
    if failure:
        raise CommandError(command, failure)
    if returncode:
        raise CommandError(
            command, f"{command[0]} exited with status {returncode}", returncode=returncode,
        )
    return b"".join(chunks).decode("utf-8", errors="replace")


def spawn_command(
    argv: Sequence[str],
    *,
    stdin_text: str,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    """Start a long-lived helper and hand it private input on stdin only.

    The caller owns the returned process. Its output is discarded, so a
    helper that keeps running (a clipboard owner, for example) never blocks
    the caller on a pipe. Private data belongs on stdin: argv is visible to
    every local user through ``/proc``.
    """
    command = tuple(str(value) for value in argv)
    if not command or not command[0].startswith("/"):
        raise ValueError("spawned commands need an absolute executable path")
    data = stdin_text.encode("utf-8")
    if len(data) > MAX_SPAWN_STDIN_BYTES:
        # A single pipe write of at most PIPE_BUF bytes never blocks the
        # caller, even when the helper has not started reading yet.
        raise ValueError(f"stdin input is limited to {MAX_SPAWN_STDIN_BYTES} bytes")
    try:
        # Values are passed directly as argv, never interpreted as shell text.
        process = subprocess.Popen(  # nosec B603
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=dict(env) if env is not None else None,
            close_fds=True,
        )
    except OSError as error:
        raise CommandError(command, f"{command[0]} could not be started") from error
    stdin = process.stdin
    try:
        if stdin is None:  # pragma: no cover - guaranteed by stdin=PIPE
            raise OSError("no input pipe")
        stdin.write(data)
    except OSError as error:
        process.kill()
        process.wait()
        raise CommandError(command, f"{command[0]} exited before reading its input") from error
    finally:
        if stdin is not None:
            with suppress(OSError):
                stdin.close()
    return process
