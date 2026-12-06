"""Application: window, style, link between the vision thread and the pages."""
import os
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import settings  # noqa: E402
from .client import Client  # noqa: E402
from .pages import EnrollPage, OverviewPage, TestPage  # noqa: E402
from .settings import APP_ID, APP_NAME  # noqa: E402
from .vision import Vision  # noqa: E402
from .widgets import Theme  # noqa: E402

CSS = """
.glass {{
  background-color: {glass_background};
  background-image: {glass_fill};
  border: {glass_border_px}px solid {glass_border};
  border-radius: {glass_radius_px}px;
  box-shadow: {glass_shadow};
  color: {text_color};
}}
.glass.stage-card {{
  border-radius: {stage_radius_px}px;
  background-color: {glass_background_solid};
  background-image: none;
}}
.glass.info-card {{ border-radius: {card_radius_px}px; padding: {card_padding_px}px; }}
.glass .subtext {{ color: {subtext_color}; }}
.hero-title {{ font-size: {hero_title_pt}pt; font-weight: {weight_title}; }}
.hero-sub {{ font-size: {hero_sub_pt}pt; }}
.instruction {{ font-size: {instruction_pt}pt; font-weight: {weight_strong}; }}
.caption-text {{ font-size: {caption_pt}pt; }}
.score {{ font-size: {score_pt}pt; font-weight: {weight_title}; font-feature-settings: "tnum"; }}
.chip {{
  background-color: {chip_background};
  border-radius: {chip_radius_px}px;
  padding: {chip_padding_v_px}px {chip_padding_h_px}px;
  font-size: {chip_pt}pt;
  font-weight: {weight_chip};
}}
.chip.ok {{ background-color: alpha({success}, {chip_tint_alpha}); color: {success}; }}
.chip.fail {{ background-color: alpha({fail}, {chip_tint_alpha}); color: {fail}; }}
.status-pill {{
  background-color: {glass_background};
  border: {glass_border_px}px solid {glass_border};
  border-radius: {chip_radius_px}px;
  padding: {chip_padding_v_px}px {chip_padding_h_px}px;
  color: {text_color};
  font-weight: {weight_chip};
}}
.dialog-icon {{ color: @accent_color; }}
"""


class App(Adw.Application):
    def __init__(self):
        snapshot = os.environ.get("IRFACE_APP_SNAPSHOT")
        # in snapshot mode, do not attach to an instance that is already running
        flags = Gio.ApplicationFlags.NON_UNIQUE if snapshot else Gio.ApplicationFlags.DEFAULT_FLAGS
        super().__init__(application_id=APP_ID, flags=flags)
        self.win = None
        self.vision = None
        self.snapshot = snapshot

    # --- startup ---
    def do_startup(self):
        Adw.Application.do_startup(self)
        GLib.set_application_name(APP_NAME)
        self.cfg = settings.load()
        scheme = os.environ.get("IRFACE_APP_SCHEME")
        if scheme:
            Adw.StyleManager.get_default().set_color_scheme(
                {"dark": Adw.ColorScheme.FORCE_DARK, "light": Adw.ColorScheme.FORCE_LIGHT}[scheme])
        from . import draw
        draw.setup(self.cfg)
        from . import pages
        pages.setup(self.cfg)
        self.theme = Theme(self.cfg)
        self._load_css()
        self.client = Client(self.cfg)
        self.engine_ready = False
        self.engine_error = None
        self.status = "loading"
        self._frame = None
        self._frame_lock = threading.Lock()
        self.vision = Vision(self.cfg, self._post)
        self.vision.start()
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", lambda *a: self._about())
        self.add_action(about)
        quit_ = Gio.SimpleAction.new("quit", None)
        quit_.connect("activate", lambda *a: self.quit())
        self.add_action(quit_)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("window.close", ["<Control>w"])

    def _load_css(self):
        a = self.cfg["app"]
        css = CSS.format(**a["style"], success=a["colors"]["success"], fail=a["colors"]["fail"],
                         card_padding_px=a["layout"]["card_padding_px"])
        prov = Gtk.CssProvider()
        prov.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        if self.win is not None:
            self.win.present()
            return
        w = self.cfg["app"]["window"]
        self.win = Adw.ApplicationWindow(application=self, title=APP_NAME,
                                         default_width=w["default_width_px"],
                                         default_height=w["default_height_px"])
        self.win.set_size_request(w["min_width_px"], w["min_height_px"])
        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()
        self.toasts.set_child(self.nav)
        self.win.set_content(self.toasts)
        self.overview = OverviewPage(self)
        self.enroll_page = EnrollPage(self, False)
        self.add_page = EnrollPage(self, True)
        self.test_page = TestPage(self)
        self.nav.add(self.overview)
        for prop in ("is-active", "suspended", "visible"):
            self.win.connect(f"notify::{prop}", lambda *a: self._update_active())
        self.nav.connect("notify::visible-page", lambda *a: self._update_active())
        self.win.present()
        self._update_active()
        if self.snapshot:
            from .debug import Snapshot
            Snapshot(self)

    def do_shutdown(self):
        if self.vision is not None:
            self.vision.stop()
            self.vision.join(self.cfg["app"]["camera"]["shutdown_wait_s"])
        Adw.Application.do_shutdown(self)

    # --- navigation ---
    def open_enroll(self, append):
        self.nav.push(self.add_page if append else self.enroll_page)

    def open_test(self):
        self.nav.push(self.test_page)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text))

    def _about(self):
        d = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID,
                            developer_name="irface",
                            comments="Unlock the screen, sudo and authorization dialogs "
                                     "with your face, using the infrared camera.")
        d.present(self.win)

    # --- camera: only while the window is active ---
    def _update_active(self):
        if self.win is None or self.vision is None:
            return
        rel = self.cfg["app"]["camera"]["release_on_focus_loss"]
        active = (self.win.get_visible() and not self.win.props.suspended
                  and (self.win.is_active() or not rel or bool(self.snapshot)))
        self.vision.set_active(active)
        page = self.nav.get_visible_page()
        if not active and self.vision.job is not None and hasattr(page, "on_status"):
            page.on_status("paused")
        elif active and self.vision.job is not None and hasattr(page, "on_status"):
            page.on_status(self.camera_status())

    def run_job(self, job):
        self.status = "starting"
        self.vision.set_job(job)
        self._update_active()

    def current_job(self):
        return self.vision.job

    def camera_status(self):
        if self.engine_error:
            return "engine"
        if not self.engine_ready:
            return "loading"
        if self.vision is not None and not self.vision.active:
            return "paused"
        return self.status

    # --- events from the vision thread ---
    def _post(self, kind, data):
        if kind == "frame":
            with self._frame_lock:
                pending = self._frame is not None
                self._frame = data
            if not pending:
                GLib.idle_add(self._flush_frame)
        else:
            GLib.idle_add(self._event, kind, data)

    def _flush_frame(self):
        with self._frame_lock:
            info, self._frame = self._frame, None
        page = self.nav.get_visible_page() if self.win else None
        if info is not None and hasattr(page, "on_frame"):
            page.on_frame(info)
        return False

    def _event(self, kind, data):
        page = self.nav.get_visible_page() if self.win else None
        if kind == "ready":
            self.engine_ready = True
            self.status = "starting"
            data = "starting"
            kind = "status"
        elif kind == "engine_error":
            self.engine_error = data
            print(f"irface-app: models not loaded: {data}", file=sys.stderr)
            kind, data = "status", "engine"
        if kind == "status":
            self.status = data
            if hasattr(page, "on_status") and self.vision.job is not None:
                page.on_status(self.camera_status())
        elif kind == "finished" and hasattr(page, "on_finished"):
            page.on_finished(data)
        return False


def main():
    return App().run(sys.argv[:1])
