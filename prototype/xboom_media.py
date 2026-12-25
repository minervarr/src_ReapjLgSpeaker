#!/usr/bin/env python3
"""Host media control for the XBOOM CLI (MPRIS -> PipeWire -> BlueZ).

The speaker's SPP transport is not an audio remote:

- outbound ``0x0A``/``0x0B`` are display notifications for the app's own
  player, and the app never sends an outbound ``0x0C``;
- inbound ``0x0A``/``0x0B``/``0x0C`` are playback requests handled by the
  phone app's own player (``g6.l.D``).

When the Linux host is the audio source, the same result is achieved through
the desktop's media interface: MPRIS (``playerctl`` over D-Bus), with PipeWire
and BlueZ carrying the change to the speaker. That is the path the desktop's
media keys use, and it works while the speaker is playing A2DP audio.

Actions target every MPRIS player (``--all-players``), like a media key. Use
``playerctl -p NAME`` directly when a machine has several players and only one
should change.

Stdlib only, no import-time I/O. ``playerctl`` is an optional external binary;
the speaker settings commands do not need it.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Callable

ACTIONS = ("play", "pause", "stop")
PLAYERCTL = "playerctl"
DEFAULT_TIMEOUT = 5.0
DEFAULT_SETTLE = 0.15

# A runner is subprocess.run-compatible. Tests inject a fake; production uses
# the stdlib function with capture_output/text/timeout.
Runner = Callable[..., subprocess.CompletedProcess]


@dataclass
class MediaResult:
    """Outcome of one local-media action."""

    action: str
    dry_run: bool = False
    players: tuple[str, ...] = ()
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    commands: tuple[tuple[str, ...], ...] = ()
    fallback: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def summary(self) -> str:
        if self.error:
            return self.error
        if self.dry_run:
            command = " ".join(self.commands[0]) if self.commands else ""
            return f"[dry-run] would run: {command}"
        names = ", ".join(self.players) or "media player"
        verb = {"play": "playing", "pause": "paused",
                "stop": "stopped"}.get(self.action, self.action)
        if self.fallback:
            verb += " (hard stop)" if self.action == "stop" else " (fallback)"
        return f"{verb} {names}"

    def as_json(self) -> dict:
        return {
            "ok": self.ok,
            "action": self.action,
            "dry_run": self.dry_run,
            "players": list(self.players),
            "before": list(self.before),
            "after": list(self.after),
            "commands": [list(command) for command in self.commands],
            "fallback": self.fallback,
            "error": self.error,
        }


def _command_line(args: tuple[str, ...]) -> tuple[str, ...]:
    """The command shown to users; the executable path stays out of the UI."""
    return (PLAYERCTL, *args)


def _run(exe: str, args: tuple[str, ...], runner: Runner,
         timeout: float) -> tuple[int, str, str]:
    command = (exe, *args)
    try:
        proc = runner(command, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, "", f"{PLAYERCTL} not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{PLAYERCTL} timed out after {timeout:g}s"
    except OSError as exc:
        return 126, "", str(exc)
    return (proc.returncode, proc.stdout or "", proc.stderr or "")


def _lines(text: str) -> tuple[str, ...]:
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def _players(exe: str, runner: Runner, timeout: float) -> tuple[list[str], str]:
    rc, out, err = _run(exe, ("--list-all",), runner, timeout)
    if rc != 0:
        return [], (err.strip() or f"{PLAYERCTL} failed (exit {rc})")
    return list(_lines(out)), ""


def _statuses(exe: str, runner: Runner, timeout: float) -> tuple[list[str], str]:
    rc, out, err = _run(exe, ("--all-players", "status"), runner, timeout)
    if rc != 0:
        return [], (err.strip() or f"{PLAYERCTL} status failed (exit {rc})")
    return list(_lines(out)), ""


def _action_args(action: str) -> tuple[str, ...]:
    return ("--all-players", action)


def control(action: str, *, dry_run: bool = False,
            playerctl: str | None = None,
            runner: Runner | None = None,
            timeout: float = DEFAULT_TIMEOUT,
            settle: float = DEFAULT_SETTLE) -> MediaResult:
    """Play, pause or stop the host's active MPRIS player.

    ``stop`` pauses first and escalates to MPRIS Stop only when pause does not
    take. That keeps the media session resumable for browsers such as Firefox,
    where Stop can close the session. No action is executed in dry-run mode and
    no player is required. Pass ``playerctl=""`` to exercise the missing-binary
    path in tests.
    """
    if action not in ACTIONS:
        raise ValueError(f"unknown media action: {action}")
    if playerctl is None:
        playerctl = shutil.which(PLAYERCTL)
    if playerctl is None:
        playerctl = ""
    if runner is None:
        runner = subprocess.run

    if dry_run:
        # Stop pauses first; MPRIS Stop is only the escalation.
        primary = (("--all-players", "pause") if action == "stop"
                   else _action_args(action))
        command = _command_line(primary)
        return MediaResult(action=action, dry_run=True, commands=(command,))

    if not playerctl:
        return MediaResult(
            action=action,
            error=(f"{PLAYERCTL} not found; install playerctl to control "
                   "host playback, or control the phone directly"),
        )

    players, player_error = _players(playerctl, runner, timeout)
    if player_error:
        return MediaResult(action=action, error=player_error)
    if not players:
        return MediaResult(
            action=action,
            error=("no MPRIS media player is running; start playback in "
                   "Firefox/mpv or control the phone directly"),
        )

    before, _ = _statuses(playerctl, runner, timeout)
    commands: list[tuple[str, ...]] = []

    def execute(args: tuple[str, ...]) -> tuple[int, str]:
        commands.append(_command_line(args))
        rc, _out, err = _run(playerctl, args, runner, timeout)
        return rc, err.strip()

    fallback = False
    if action == "stop":
        # Pause first. MPRIS Stop is optional and some players (Firefox) close
        # the media session on Stop, which prevents a later `play`.
        rc, err = execute(("--all-players", "pause"))
        if rc != 0:
            fallback = True
            rc, err = execute(("--all-players", "stop"))
    else:
        rc, err = execute(_action_args(action))

    if rc != 0:
        detail = f": {err}" if err else ""
        return MediaResult(action=action, players=tuple(players),
                           before=tuple(before), commands=tuple(commands),
                           fallback=fallback,
                           error=f"{PLAYERCTL} {action} failed{detail}")

    if settle > 0:
        time.sleep(settle)
    after, _ = _statuses(playerctl, runner, timeout)

    # If pause did not take, escalate to MPRIS Stop and check again.
    if (action == "stop" and not fallback
            and any(status.lower() == "playing" for status in after)):
        fallback = True
        rc, err = execute(("--all-players", "stop"))
        if rc != 0:
            detail = f": {err}" if err else ""
            return MediaResult(action=action, players=tuple(players),
                               before=tuple(before), after=tuple(after),
                               commands=tuple(commands), fallback=True,
                               error=f"{PLAYERCTL} stop failed{detail}")
        if settle > 0:
            time.sleep(settle)
        after, _ = _statuses(playerctl, runner, timeout)

    if (action == "stop"
            and any(status.lower() == "playing" for status in after)):
        return MediaResult(
            action=action, players=tuple(players), before=tuple(before),
            after=tuple(after), commands=tuple(commands), fallback=fallback,
            error=("the media player is still playing after stop/pause; "
                   "control it with its own interface"),
        )

    return MediaResult(action=action, players=tuple(players),
                       before=tuple(before), after=tuple(after),
                       commands=tuple(commands), fallback=fallback)
