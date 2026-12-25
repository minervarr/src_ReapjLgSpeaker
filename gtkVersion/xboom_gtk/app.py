from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from .window import MainWindow  # noqa: E402


class XboomApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="local.xboom.Gtk",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        GLib.set_application_name("XBOOM Control")

    def do_activate(self):
        window = self.props.active_window
        if window is None:
            try:
                window = MainWindow(application=self)
            except Exception as exc:  # noqa: BLE001 - startup failure
                print(f"xboom-gtk: {exc}", file=sys.stderr)
                self.quit()
                return
        window.present()
