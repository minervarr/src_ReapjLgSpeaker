"""Build profile and library selection for the GTK frontend.

Two build trees are supported, both produced by ``CMakePresets.json``:

    build/release   Release: optimised, NDEBUG, stack protection, LTO
    build/debug     Debug: -O0 -g, all developer pages

The release profile is the default because it is what a user runs. It also
turns off the developer surfaces (frame monitor, command console, raw blocks)
so the window stays a plain speaker control panel. ``XB_DEV=1`` or ``--dev``
turns those surfaces back on without rebuilding; ``XB_PROFILE=debug`` (or
``--debug``) selects the debug library and developer surfaces together.

Precedence: command-line flags, then ``XB_PROFILE``/``XB_DEV``, then the
default. ``XB_FFI_LIB`` still names one shared object directly and bypasses
profile lookup.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

PROFILE_RELEASE = "release"
PROFILE_DEBUG = "debug"
PROFILES = (PROFILE_RELEASE, PROFILE_DEBUG)
DEFAULT_PROFILE = PROFILE_RELEASE

ENV_PROFILE = "XB_PROFILE"
ENV_DEV = "XB_DEV"
ENV_LIBRARY = "XB_FFI_LIB"

LIBRARY_NAME = "libxboom_ffi.so"

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_PROFILE_FLAGS = {"--release": PROFILE_RELEASE, "--debug": PROFILE_DEBUG}
_DEV_FLAG = "--dev"


def parse_profile(value: str) -> str:
    """Return a canonical profile name or raise ValueError."""
    name = (value or "").strip().lower()
    if name in PROFILES:
        return name
    raise ValueError(
        f"unknown build profile {value!r}; expected one of "
        + ", ".join(PROFILES))


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


@dataclass(frozen=True)
class Profile:
    """The profile the process runs with."""

    name: str
    developer_ui: bool

    @property
    def is_release(self) -> bool:
        return self.name == PROFILE_RELEASE


_configured_name: str | None = None
_configured_dev: bool | None = None
_active: Profile | None = None


def configure(name: str | None = None, developer: bool | None = None) -> None:
    """Pin the profile for this process; None keeps the environment value."""
    global _configured_name, _configured_dev, _active
    if name is not None:
        _configured_name = parse_profile(name)
    if developer is not None:
        _configured_dev = bool(developer)
    _active = None


def reset() -> None:
    """Forget the pinned profile; tests call this between cases."""
    global _configured_name, _configured_dev, _active
    _configured_name = None
    _configured_dev = None
    _active = None


def active() -> Profile:
    """Resolve the process profile exactly once."""
    global _active
    if _active is not None:
        return _active
    name = _configured_name
    if name is None:
        raw = os.environ.get(ENV_PROFILE, "").strip()
        name = parse_profile(raw) if raw else DEFAULT_PROFILE
    developer = (_configured_dev if _configured_dev is not None
                 else env_flag(ENV_DEV))
    _active = Profile(name, developer or name == PROFILE_DEBUG)
    return _active


def consume_flags(argv: Sequence[str]) -> tuple[list[str], str | None, bool]:
    """Strip ``--release``, ``--debug`` and ``--dev`` from an argv list.

    Returns ``(argv, profile_name, developer)``. Everything after a literal
    ``--`` is passed through untouched.
    """
    rest: list[str] = []
    name: str | None = None
    developer = False
    passthrough = False
    for index, argument in enumerate(argv):
        if index == 0:
            rest.append(argument)
            continue
        if passthrough:
            rest.append(argument)
            continue
        if argument == "--":
            passthrough = True
            rest.append(argument)
            continue
        if argument in _PROFILE_FLAGS:
            name = _PROFILE_FLAGS[argument]
        elif argument == _DEV_FLAG:
            developer = True
        else:
            rest.append(argument)
    return rest, name, developer


def source_root() -> Path:
    """The gtkVersion directory that holds the build trees."""
    return Path(__file__).resolve().parents[1]


def library_roots() -> list[Path]:
    """Where to look for build trees, in order, without duplicates."""
    candidates: Iterable[Path] = (
        source_root(),
        Path.cwd(),
        Path.cwd().parent,
    )
    seen: set[Path] = set()
    roots: list[Path] = []
    for root in candidates:
        resolved = root.resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


def library_candidates(name: str,
                       roots: Iterable[Path] | None = None) -> list[Path]:
    """Shared-object paths for a profile, best first.

    The requested profile comes first, then the legacy in-place ``build/lib``
    tree, then the other profile. Deduplicated, order preserved.
    """
    preferred = parse_profile(name)
    if preferred == PROFILE_RELEASE:
        fallback = PROFILE_DEBUG
    else:
        fallback = PROFILE_RELEASE
    search = list(roots) if roots is not None else library_roots()

    seen: set[Path] = set()
    result: list[Path] = []
    for directory in (preferred, None, fallback):
        for root in search:
            base = Path(root) / "build"
            if directory is not None:
                base = base / directory
            path = base / "lib" / LIBRARY_NAME
            if path not in seen:
                seen.add(path)
                result.append(path)
    return result


def profile_library(name: str,
                    roots: Iterable[Path] | None = None) -> Path | None:
    """The library built for that profile specifically, if it exists.

    Unlike :func:`library_candidates` this never falls back to another
    profile, so a caller can tell whether the requested build tree is there.
    """
    preferred = parse_profile(name)
    search = list(roots) if roots is not None else library_roots()
    for root in search:
        path = Path(root) / "build" / preferred / "lib" / LIBRARY_NAME
        if path.is_file():
            return path
    return None
