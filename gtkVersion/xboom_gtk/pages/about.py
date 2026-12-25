from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from .. import __version__, ffi, profile, protocol  # noqa: E402


class AboutPage(Adw.PreferencesPage):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._dev = bool(getattr(window, "dev", False))
        self.native_group = None

        application = Adw.PreferencesGroup()
        application.set_title("Application")
        self._row(application, "XBOOM Control", f"Version {__version__}")
        if self._dev:
            self._row(application, "Python", sys.version.split()[0])
            self._row(application, "PyGObject", gi.__version__)
            self._row(application, "GTK",
                      f"{Gtk.get_major_version()}."
                      f"{Gtk.get_minor_version()}."
                      f"{Gtk.get_micro_version()}")
            self._row(application, "libadwaita",
                      f"{Adw.get_major_version()}."
                      f"{Adw.get_minor_version()}."
                      f"{Adw.get_micro_version()}")
            active = profile.active()
            self._row(application, "Profile",
                      f"{active.name}"
                      f"{', developer tools' if active.developer_ui else ''}")
            self._row(application, "Native library",
                      str(ffi.loaded_path() or "not loaded"))
        self.add(application)

        if self._dev:
            active = profile.active()
            native = Adw.PreferencesGroup()
            native.set_title("Native core")
            self._row(native, "C ABI version",
                      str(ffi.get_lib().xb_ffi_version()))
            self._row(native, "Atlas rows", str(len(protocol.read_atlas())))
            self._row(native, "Protocol core",
                      "ccxxVersion: frame codec, atlas, classifier, session "
                      "and BlueZ RFCOMM")
            self._row(native, "Build profile", active.name)
            self.native_group = native
            self.add(native)

        safety = Adw.PreferencesGroup()
        safety.set_title("Scope and safety")
        safety.set_description(
            "Offline device control only. No telemetry, accounts, cloud sync "
            "or network calls.")
        self._row(safety, "Blocked commands",
                  "Firmware transfer (0x0E) and the factory/reset command "
                  "family (0x46) are refused by the native client."
                  if self._dev else
                  "Firmware updates and factory reset are not available.")
        self._row(safety, "Evidence",
                  "The atlas carries static and observed rows. Static rows are "
                  "reconstructions, not hardware verification."
                  if self._dev else
                  "This app controls the speaker. It never pairs it and never "
                  "writes settings on its own.")
        self._row(safety, "Hardware",
                  "Only the 2026-10-24/25 checks recorded in PLAN.md are "
                  "hardware-verified. This application does not test the "
                  "speaker automatically."
                  if self._dev else
                  "Keep the phone's XBOOM app disconnected while this app is "
                  "connected: the speaker accepts one connection at a time.")
        self.add(safety)

    @staticmethod
    def _row(group: Adw.PreferencesGroup, title: str, subtitle: str) -> None:
        row = Adw.ActionRow()
        row.set_title(title)
        row.set_subtitle(subtitle)
        group.add(row)
