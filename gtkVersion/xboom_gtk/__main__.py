from __future__ import annotations

import os
import sys

from . import __version__, ffi, profile


def _loaded_profile_note(active: profile.Profile) -> None:
    """One stderr line when the requested build tree is missing."""
    if os.environ.get(profile.ENV_LIBRARY):
        return
    loaded = ffi.loaded_path()
    if loaded is None:
        return
    if profile.profile_library(active.name) is not None:
        return
    expected = (profile.source_root() / "build" / active.name / "lib"
                / profile.LIBRARY_NAME)
    print(f"xboom-gtk: no {active.name} build at {expected}; "
          f"using {loaded}", file=sys.stderr)


def main(argv=None) -> int:
    arguments, name, developer = profile.consume_flags(
        list(sys.argv if argv is None else argv))
    try:
        profile.configure(name, developer if developer else None)
        active = profile.active()
    except ValueError as exc:
        print(f"xboom-gtk: {exc}", file=sys.stderr)
        return 2

    try:
        ffi.get_lib()
    except RuntimeError as exc:
        print(f"xboom-gtk: {exc}", file=sys.stderr)
        return 1
    _loaded_profile_note(active)

    if arguments[1:2] == ["--version"]:
        surfaces = "developer tools on" if active.developer_ui else "simple UI"
        print(f"XBOOM Control {__version__} "
              f"({active.name} profile, {surfaces}, {ffi.loaded_path()})")
        return 0

    from .app import XboomApplication

    application = XboomApplication()
    return application.run(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
