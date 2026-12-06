"""Development only: save the window as PNG and exit.

  IRFACE_APP_SNAPSHOT=/path.png       file to write
  IRFACE_APP_PAGE=overview|enroll|add|test
  IRFACE_APP_DEMO=forced state: progress, success, password, wrongpw, ok, fail, thr,
                  privacy, busy, paused, loading, nodaemon, noenroll, remove
  IRFACE_APP_SCHEME=dark|light
  IRFACE_APP_SIZE=WIDTHxHEIGHT
"""
import os

import numpy as np
from gi.repository import GLib, Gtk

from .dialogs import WRONG_PASSWORD

BLOCKING = ("privacy", "busy", "paused", "loading", "nodaemon", "noenroll", "nocamera")


class Snapshot:
    def __init__(self, app):
        self.app = app
        self.path = app.snapshot
        self.page = os.environ.get("IRFACE_APP_PAGE", "overview")
        self.demo = os.environ.get("IRFACE_APP_DEMO", "")
        delay = app.cfg["app"]["debug"]["snapshot_delay_ms"]
        size = os.environ.get("IRFACE_APP_SIZE")
        if size:
            app.win.set_default_size(*map(int, size.split("x")))
        GLib.idle_add(self._go)
        GLib.timeout_add(delay, self._shoot)

    def _go(self):
        app, demo = self.app, self.demo
        if self.page == "enroll":
            app.open_enroll(False)
        elif self.page == "add":
            app.open_enroll(True)
        elif self.page == "test":
            app.open_test()
        page = app.nav.get_visible_page()
        if demo == "remove":
            page._remove()
        if self.page in ("enroll", "add"):
            job = page.job
            n = len(job.bins)
            if demo == "progress":
                for i, b in enumerate(job.bins):
                    job.counts[i] = b["target"] if i <= n // 2 else 0
                job.calibrated = True
            elif demo in ("success", "password", "wrongpw"):
                if demo == "success":
                    page._auto_ask = lambda job: False
                job.counts = [b["target"] for b in job.bins]
                job.embs = list(np.eye(len(job.bins), app.cfg["recognizer"]["input_size"]))
                GLib.timeout_add(app.cfg["app"]["motion"]["crossfade_ms"], self._finish, page, job)
        if self.page == "test" and demo in ("ok", "fail"):
            orig = page.on_frame

            def forced(info):
                if info.face is not None:
                    info.forced = demo == "ok"
                orig(info)
            page.on_frame = forced
        if self.page == "test" and demo == "thr":
            GLib.timeout_add(app.cfg["app"]["motion"]["success_hold_ms"],
                             lambda: page.gauge.set_threshold(page.gauge.tmax) and False)
        if demo in BLOCKING:
            GLib.timeout_add(app.cfg["app"]["motion"]["crossfade_ms"], self._block, page)
        return False

    def _finish(self, page, job):
        job.result, job.finished = "done", True
        page.on_finished(job)
        if self.demo == "wrongpw":
            mo = self.app.cfg["app"]["motion"]
            GLib.timeout_add(mo["success_hold_ms"] + mo["crossfade_ms"], self._wrong)
        return False

    def _wrong(self):
        d = self.app.win.get_visible_dialog()
        if d is not None:
            d.entry.set_text("x")
            d._reply({"ok": False, "reason": WRONG_PASSWORD})
        return False

    def _block(self, page):
        self.app.run_job(None)
        if hasattr(page, "job"):
            page.job = None
        page.card.set_status(self.demo)
        return False

    def _shoot(self):
        win = self.app.win
        w, h = win.get_width(), win.get_height()
        paint = Gtk.WidgetPaintable.new(win)
        snap = Gtk.Snapshot()
        paint.snapshot(snap, w, h)
        node = snap.to_node()
        if node is not None:
            tex = win.get_renderer().render_texture(node, None)
            tex.save_to_png(self.path)
            print(f"snapshot: {self.path} ({w}x{h})")
        self.app.quit()
        return False
