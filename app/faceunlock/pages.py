"""Pages: Overview, guided Enrollment, Recognition test."""
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .client import DaemonError  # noqa: E402
from .dialogs import PasswordDialog  # noqa: E402
from .settings import APP_NAME, fmt_num  # noqa: E402
from .vision import Enrollment, Recognition  # noqa: E402
from .widgets import CameraStage, Scanner, ScoreGauge  # noqa: E402

# decimals shown (set from the config in setup())
SCORE_DIGITS = LATENCY_DIGITS = None


def setup(cfg):
    global SCORE_DIGITS, LATENCY_DIGITS
    SCORE_DIGITS = cfg["app"]["test"]["score_digits"]
    LATENCY_DIGITS = cfg["app"]["test"]["latency_digits"]

# stage states: (position, icon, title, subtitle)
STATUS = {
    "loading": ("bottom", None, "Preparing face recognition…", ""),
    "starting": ("bottom", None, "Starting the camera…", ""),
    "busy": ("bottom", None, "Camera busy with an authentication, retrying…", ""),
    "noframes": ("bottom", None, "The camera is not responding, retrying…", ""),
    "error": ("bottom", None, "Camera unavailable, retrying…", ""),
    "privacy": ("center", "camera-disabled-symbolic", "The camera is closed",
                "Open the camera privacy shutter or switch"),
    "nocamera": ("center", "camera-hardware-disabled-symbolic", "IR camera not found",
                 "Check that the camera is connected and enabled"),
    "paused": ("center", "media-playback-pause-symbolic", "Paused",
               "The camera is free for unlocking. Come back to this window to continue"),
    "nodaemon": ("center", "network-offline-symbolic", "Service unreachable",
                 "The irfaced service is not responding"),
    "noenroll": ("center", "avatar-default-symbolic", "No face enrolled",
                 "Enroll your face to test it"),
    "engine": ("center", "dialog-warning-symbolic", "Models not available", ""),
    "live": (None, None, "", ""),
}


def _clamp(app, wide=False):
    w = app.cfg["app"]["window"]
    if wide:
        return Adw.Clamp(maximum_size=w["camera_max_px"], tightening_threshold=w["camera_tighten_px"])
    return Adw.Clamp(maximum_size=w["content_max_px"], tightening_threshold=w["content_tighten_px"])


def _page_box(app):
    lay = app.cfg["app"]["layout"]
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["section_spacing_px"])
    for side in ("top", "bottom", "start", "end"):
        getattr(box, f"set_margin_{side}")(lay["page_margin_px"])
    return box


def _toolbar(content, title_widget=None):
    view = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    if title_widget is not None:
        hb.set_title_widget(title_widget)
    view.add_top_bar(hb)
    scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
    scroller.set_child(content)
    view.set_content(scroller)
    return view, hb


def _pill(label, css=None, icon=None):
    b = Gtk.Button()
    if icon:
        b.set_child(Adw.ButtonContent(label=label, icon_name=icon))
    else:
        b.set_label(label)
    b.add_css_class("pill")
    if css:
        b.add_css_class(css)
    return b


class FadeLabel(Gtk.Stack):
    """Label that changes text with a crossfade."""

    def __init__(self, app, css):
        super().__init__(transition_type=Gtk.StackTransitionType.CROSSFADE,
                         transition_duration=app.cfg["app"]["motion"]["crossfade_ms"],
                         interpolate_size=True, hhomogeneous=False, vhomogeneous=False)
        self.labels = []
        for name in ("a", "b"):
            lb = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
            for c in css:
                lb.add_css_class(c)
            self.add_named(lb, name)
            self.labels.append(lb)
        self.text = None

    def set_text(self, text):
        if text == self.text:
            return
        self.text = text
        cur = self.get_visible_child()
        nxt = self.labels[1] if cur is self.labels[0] else self.labels[0]
        nxt.set_label(text)
        self.set_visible_child(nxt)


class StageCard(Gtk.Overlay):
    """Camera stage (dark glass) with the states on top."""

    def __init__(self, app, mode):
        super().__init__()
        self.app = app
        st, lay = app.cfg["app"]["style"], app.cfg["app"]["layout"]
        self.add_css_class("glass")
        self.add_css_class("stage-card")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.stage = CameraStage(app.cfg, app.theme, mode)
        self.set_child(self.stage)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                               transition_duration=app.cfg["app"]["motion"]["crossfade_ms"])
        self.stack.set_can_target(False)
        self.stack.add_named(Gtk.Box(), "none")
        # state in the center (blocking)
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["spacing_px"],
                         halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        center.set_margin_start(lay["hero_padding_px"])
        center.set_margin_end(lay["hero_padding_px"])
        self.c_icon = Gtk.Image(pixel_size=st["status_icon_px"])
        self.c_icon.add_css_class("subtext")
        self.c_title = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.c_title.add_css_class("instruction")
        self.c_sub = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.c_sub.add_css_class("subtext")
        for w in (self.c_icon, self.c_title, self.c_sub):
            center.append(w)
        self.stack.add_named(center, "center")
        # pill at the bottom (non-blocking waits)
        pill = Gtk.Box(spacing=lay["spacing_px"], halign=Gtk.Align.CENTER, valign=Gtk.Align.END)
        pill.add_css_class("status-pill")
        pill.set_margin_bottom(st["pill_margin_px"])
        pill.append(Adw.Spinner())
        self.p_label = Gtk.Label()
        pill.append(self.p_label)
        self.stack.add_named(pill, "bottom")
        self.add_overlay(self.stack)
        self.status = None

    def set_status(self, status, detail=""):
        if status == self.status and not detail:
            return
        self.status = status
        where, icon, title, sub = STATUS[status]
        if where == "center":
            self.c_icon.set_from_icon_name(icon)
            self.c_title.set_label(title)
            self.c_sub.set_label(detail or sub)
            self.c_sub.set_visible(bool(detail or sub))
        elif where == "bottom":
            self.p_label.set_label(title)
        self.stack.set_visible_child_name(where or "none")
        self.stage.set_blocked(where == "center")
        if where is not None and status not in ("busy", "noframes", "error"):
            self.stage.set_live(False)


class OverviewPage(Adw.NavigationPage):
    def __init__(self, app):
        super().__init__(title=APP_NAME, tag="overview")
        self.app = app
        cfg = app.cfg
        lay, st = cfg["app"]["layout"], cfg["app"]["style"]
        box = _page_box(app)

        # hero: animated scanner on dark glass
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["spacing_px"])
        hero.add_css_class("glass")
        hero.add_css_class("hero")
        for side in ("top", "bottom", "start", "end"):
            getattr(hero, f"set_margin_{side}")(0)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["small_spacing_px"])
        for side in ("top", "bottom", "start", "end"):
            getattr(inner, f"set_margin_{side}")(lay["hero_padding_px"])
        self.scanner = Scanner(cfg, app.theme)
        self.scanner.set_halign(Gtk.Align.CENTER)
        inner.append(self.scanner)
        title = Gtk.Label(label=APP_NAME)
        title.add_css_class("hero-title")
        inner.append(title)
        self.status = FadeLabel(app, ["hero-sub", "subtext"])
        self.status.set_text("Checking status…")
        inner.append(self.status)
        self.chips = Gtk.Box(spacing=lay["small_spacing_px"], halign=Gtk.Align.CENTER)
        self.chips.set_margin_top(lay["small_spacing_px"])
        self.chip_samples = self._chip("view-grid-symbolic")
        self.chip_thr = self._chip("emblem-default-symbolic")
        inner.append(self.chips)
        hero.append(inner)
        box.append(hero)

        # actions
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["spacing_px"],
                          halign=Gtk.Align.CENTER)
        self.b_enroll = _pill("Enroll face", "suggested-action")
        self.b_enroll.set_size_request(lay["button_min_width_px"], -1)
        self.b_enroll.connect("clicked", lambda *a: app.open_enroll(False))
        actions.append(self.b_enroll)
        row = Gtk.Box(spacing=lay["spacing_px"], homogeneous=True)
        self.b_add = _pill("Add samples", icon="list-add-symbolic")
        self.b_add.connect("clicked", lambda *a: app.open_enroll(True))
        self.b_test = _pill("Test recognition", icon="camera-web-symbolic")
        self.b_test.connect("clicked", lambda *a: app.open_test())
        row.append(self.b_add)
        row.append(self.b_test)
        actions.append(row)
        box.append(actions)

        # where it works
        where = Adw.PreferencesGroup(title="Where it works",
                                     description="Your face works like your password, but only here: "
                                                 "if you are not recognized you can always type it.")
        for icon, t, sub in (
                ("system-lock-screen-symbolic", "Lock screen",
                 "Look at the screen to unlock, like with a fingerprint"),
                ("utilities-terminal-symbolic", "Terminal",
                 "sudo and su accept your face"),
                ("dialog-password-symbolic", "Authorization dialogs",
                 "Software installs and system settings"),
                ("system-reboot-symbolic", "First login after boot",
                 "Password required: it unlocks the GNOME keyring")):
            r = Adw.ActionRow(title=t, subtitle=sub)
            r.add_prefix(Gtk.Image.new_from_icon_name(icon))
            where.add(r)
        box.append(where)

        tips = Adw.PreferencesGroup(title="Tips")
        for icon, t, sub in (
                ("list-add-symbolic", "Glasses, hat, different light",
                 "Use “Add samples” to teach the variations"),
                ("camera-photo-symbolic", "Infrared camera",
                 "Works in the dark too; phone screens look black in IR")):
            r = Adw.ActionRow(title=t, subtitle=sub)
            r.add_prefix(Gtk.Image.new_from_icon_name(icon))
            tips.add(r)
        box.append(tips)

        danger = Adw.PreferencesGroup()
        self.b_remove = Adw.ButtonRow(title="Delete face", start_icon_name="user-trash-symbolic")
        self.b_remove.add_css_class("destructive-action")
        self.b_remove.connect("activated", lambda *a: self._remove())
        danger.add(self.b_remove)
        box.append(danger)

        clamp = _clamp(app)
        clamp.set_child(box)
        view, hb = _toolbar(clamp, Adw.WindowTitle(title=APP_NAME))
        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Main menu")
        from gi.repository import Gio
        m = Gio.Menu()
        m.append("About", "app.about")
        menu.set_menu_model(m)
        hb.pack_end(menu)
        self.set_child(view)
        self.connect("showing", lambda *a: self.refresh())
        self.enrolled = None

    def _chip(self, icon):
        st = self.app.cfg["app"]["style"]
        b = Gtk.Box(spacing=self.app.cfg["app"]["layout"]["small_spacing_px"])
        b.add_css_class("chip")
        img = Gtk.Image.new_from_icon_name(icon)
        img.set_pixel_size(st["chip_icon_px"])
        b.append(img)
        lb = Gtk.Label()
        b.append(lb)
        b.label = lb
        self.chips.append(b)
        return b

    def refresh(self):
        def work():
            try:
                res = self.app.client.status()
            except DaemonError as e:
                res = {"error": str(e)}
            GLib.idle_add(self._show, res)
        threading.Thread(target=work, daemon=True).start()

    def _show(self, res):
        if "error" in res:
            self.status.set_text("The irfaced service is not responding")
            self.chips.set_visible(False)
            enrolled = False
        else:
            enrolled = res["enrolled"]
            self.status.set_text("Face enrolled: ready to unlock" if enrolled
                                 else "No face enrolled")
            self.chip_samples.label.set_label(f"{res['samples']} samples")
            self.chip_thr.label.set_label(f"threshold {fmt_num(res['threshold'], SCORE_DIGITS)}")
            self.chip_samples.set_visible(enrolled)
            self.chips.set_visible(True)
        self.enrolled = enrolled
        self.scanner.set_enrolled(enrolled)
        self.b_enroll.set_label("Enroll again" if enrolled else "Enroll face")
        for b in (self.b_add, self.b_test, self.b_remove):
            b.set_sensitive(enrolled)
        return False

    def _remove(self):
        c = self.app.client
        d = PasswordDialog(self.app.cfg, "Delete your face?",
                           "Face unlock will stop working until you enroll again. "
                           "Confirm with your account password.",
                           "Delete", True, c.remove, self._removed, "user-trash-symbolic")
        d.present(self.app.win)

    def _removed(self, reply):
        self.app.toast("Face deleted")
        self.refresh()


class EnrollPage(Adw.NavigationPage):
    def __init__(self, app, append):
        super().__init__(title="Add samples" if append else "Enrollment",
                         tag="add" if append else "enroll")
        self.app, self.append = app, append
        cfg = app.cfg
        lay = cfg["app"]["layout"]
        self.hold = cfg["app"]["motion"]["state_hold_frames"]
        self.total = sum(b["target"] for b in cfg["app"]["enroll"]["bins"])
        box = _page_box(app)
        self.card = StageCard(app, "enroll")
        box.append(self.card)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["small_spacing_px"])
        self.instr = FadeLabel(app, ["instruction"])
        self.caption = FadeLabel(app, ["dim-label", "caption-text"])
        texts.append(self.instr)
        texts.append(self.caption)
        self.texts = Gtk.Revealer(child=texts, reveal_child=True,
                                  transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                  transition_duration=cfg["app"]["motion"]["crossfade_ms"])
        box.append(self.texts)
        buttons = Gtk.Box(spacing=lay["spacing_px"], halign=Gtk.Align.CENTER)
        self.b_restart = _pill("Start over", icon="view-refresh-symbolic")
        self.b_restart.connect("clicked", lambda *a: self.start())
        self.b_save = _pill("Save", "suggested-action", icon="object-select-symbolic")
        self.b_save.connect("clicked", lambda *a: self.ask_password())
        buttons.append(self.b_restart)
        buttons.append(self.b_save)
        box.append(buttons)
        clamp = _clamp(app, wide=True)
        clamp.set_child(box)
        view, _ = _toolbar(clamp)
        self.set_child(view)
        self.job = None
        self.done_job = None
        self.pending_hint, self.pending_n = None, 0
        self.connect("showing", lambda *a: self.start())
        self.connect("hidden", lambda *a: self.stop())

    def start(self):
        self.job = Enrollment(self.app.cfg)
        self.card.stage.reset()
        self.card.stage.set_success(False)
        self.instr.set_text(self.job.bins[0]["hint"])
        self.caption.set_text(
            "Move your head slowly: the ring fills in the directions you cover"
            if not self.append else
            "Add a variation: glasses, different light, another hairstyle")
        self.b_save.set_visible(False)
        self.b_restart.set_visible(False)
        self.app.run_job(self.job)
        self.on_status(self.app.camera_status())

    def stop(self):
        if self.app.current_job() is self.job:
            self.app.run_job(None)

    def on_status(self, status):
        if self.job is None or self.job.finished:
            return
        self.card.set_status(status)
        self.texts.set_reveal_child(STATUS[status][0] != "center")

    def on_frame(self, info):
        if self.job is None or self.job.finished:
            return
        self.card.set_status("live")
        self.texts.set_reveal_child(True)
        self.card.stage.set_frame(info)
        if info.hint != self.pending_hint:
            self.pending_hint, self.pending_n = info.hint, 0
        self.pending_n += 1
        if self.pending_n >= self.hold:
            self.instr.set_text(info.hint)
        got = sum(min(c, b["target"]) for c, b in zip(self.job.counts, self.job.bins))
        self.caption.set_text(f"{got} of {self.total} samples")
        self.b_restart.set_visible(got > 0)

    def on_finished(self, job):
        if job is not self.job or job is self.done_job:
            return
        self.done_job = job
        stage = self.card.stage
        self.card.set_status("live")
        self.b_restart.set_visible(True)
        for sp, p in zip(stage.fill, job.progress()):
            sp.set(p)
        stage.cur_on.set(0.0)
        if job.result == "done":
            stage.set_state("ok")
            stage.set_success(True)
            self.instr.set_text(self.app.cfg["app"]["enroll"]["texts"]["done"])
            self.caption.set_text(f"{len(job.embs)} samples collected. "
                                  "Confirm with your password to save them")
            self.b_save.set_visible(True)
            GLib.timeout_add(self.app.cfg["app"]["motion"]["success_hold_ms"], self._auto_ask, job)
        else:
            stage.set_state("fail")
            self.instr.set_text(self.app.cfg["app"]["enroll"]["texts"]["timeout"])
            self.caption.set_text("Too few samples: move closer, look at the screen and try again")
            self.b_restart.set_label("Try again")

    def _auto_ask(self, job):
        if job is self.job and self.get_mapped():
            self.ask_password()
        return False

    def ask_password(self):
        job, c, append = self.job, self.app.client, self.append

        def request(pw):
            saved = c.embeddings() if append else None
            return c.save(pw, job.selection(saved), append)

        d = PasswordDialog(self.app.cfg, "Confirm with your password",
                           "For security, a face can only be saved with your account "
                           "password, never with the face itself.",
                           "Save", False, request, self._saved, "dialog-password-symbolic")
        d.present(self.app.win)

    def _saved(self, reply):
        n = reply.get("samples")
        self.app.toast(f"Face saved · {n} samples" if n else "Face saved")
        self.app.nav.pop_to_tag("overview")


class TestPage(Adw.NavigationPage):
    def __init__(self, app):
        super().__init__(title="Test", tag="test")
        self.app = app
        cfg = app.cfg
        lay = cfg["app"]["layout"]
        self.hold = cfg["app"]["motion"]["state_hold_frames"]
        box = _page_box(app)
        self.card = StageCard(app, "test")
        box.append(self.card)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["spacing_px"])
        info.add_css_class("glass")
        info.add_css_class("info-card")
        top = Gtk.Box(spacing=lay["spacing_px"])
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.score = Gtk.Label(label="–", xalign=0)
        self.score.add_css_class("score")
        cap = Gtk.Label(label="similarity", xalign=0)
        cap.add_css_class("subtext")
        cap.add_css_class("caption-text")
        left.append(self.score)
        left.append(cap)
        top.append(left)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["small_spacing_px"],
                        hexpand=True, halign=Gtk.Align.END, valign=Gtk.Align.CENTER)
        self.chip = Gtk.Box(spacing=lay["small_spacing_px"], halign=Gtk.Align.END)
        self.chip.add_css_class("chip")
        self.chip_icon = Gtk.Image(pixel_size=cfg["app"]["style"]["chip_icon_px"])
        self.chip_label = Gtk.Label()
        self.chip.append(self.chip_icon)
        self.chip.append(self.chip_label)
        self.latency = Gtk.Label(xalign=1)
        self.latency.add_css_class("subtext")
        self.latency.add_css_class("caption-text")
        right.append(self.chip)
        right.append(self.latency)
        top.append(right)
        info.append(top)
        self.gauge = ScoreGauge(cfg, app.theme, lambda v: fmt_num(v, SCORE_DIGITS))
        self.gauge.value.on_change = self._score_text
        self.gauge.on_threshold = self._threshold_moved
        info.append(self.gauge)
        box.append(info)

        # threshold: explanation, suggestion, apply
        thr = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["small_spacing_px"])
        thr.add_css_class("glass")
        thr.add_css_class("info-card")
        head = Gtk.Box(spacing=lay["spacing_px"])
        t = Gtk.Label(label="Recognition threshold", xalign=0, hexpand=True)
        t.add_css_class("heading")
        head.append(t)
        self.saved_label = Gtk.Label(xalign=1)
        self.saved_label.add_css_class("subtext")
        self.saved_label.add_css_class("caption-text")
        head.append(self.saved_label)
        thr.append(head)
        expl = Gtk.Label(wrap=True, xalign=0, label=(
            "Drag the handle on the bar: you see at once whether you would be recognized "
            "with that threshold. Higher is more secure but can fail more often (glasses, "
            "hard angles, low light); lower is faster and more tolerant, but less "
            "secure."))
        expl.add_css_class("subtext")
        thr.append(expl)
        row = Gtk.Box(spacing=lay["spacing_px"])
        row.set_margin_top(lay["small_spacing_px"])
        self.b_suggest = Gtk.Button()
        self.b_suggest.add_css_class("pill")
        self.b_suggest.add_css_class("flat")
        self.b_suggest.set_sensitive(False)
        self.b_suggest.connect("clicked", lambda *a: self.gauge.set_threshold(self.suggested))
        row.append(self.b_suggest)
        row.append(Gtk.Box(hexpand=True))
        self.b_apply = _pill("Apply", "suggested-action")
        self.b_apply.set_sensitive(False)
        self.b_apply.connect("clicked", lambda *a: self._apply_threshold())
        row.append(self.b_apply)
        thr.append(row)
        box.append(thr)
        tc = cfg["app"]["test"]
        self.suggest_cfg = tc
        self.recent = []
        self.suggested = None
        self.last_info = None
        self.saved_thr = cfg["auth"]["match_threshold"]
        self._suggest_text()

        clamp = _clamp(app, wide=True)
        clamp.set_child(box)
        view, _ = _toolbar(clamp)
        self.set_child(view)
        self.job = None
        self.raw, self.raw_n, self.shown = None, 0, None
        self._set_chip("wait")
        self.connect("showing", lambda *a: self.start())
        self.connect("hidden", lambda *a: self.stop())

    def _score_text(self, v):
        self.score.set_label(fmt_num(max(v, 0.0), SCORE_DIGITS) if self.shown not in (None, "none", "wait")
                             else "–")

    def _set_chip(self, kind):
        icons = {"ok": "object-select-symbolic", "fail": "dialog-warning-symbolic",
                 "none": "avatar-default-symbolic", "wait": "camera-web-symbolic"}
        text = {"ok": "Recognized", "fail": "Not recognized", "none": "No face",
                "wait": "Waiting"}
        for k in ("ok", "fail"):
            self.chip.remove_css_class(k)
        if kind in ("ok", "fail"):
            self.chip.add_css_class(kind)
        self.chip_icon.set_from_icon_name(icons[kind])
        self.chip_label.set_label(text[kind])

    def _threshold_moved(self, v):
        self.b_apply.set_sensitive(v != self.saved_thr)
        if self.last_info is not None:
            self._evaluate(self.last_info, immediate=True)

    def _suggest_text(self):
        if self.suggested is None:
            n = len(self.recent)
            self.b_suggest.set_label(
                f"Finding the right threshold for you… {n}/{self.suggest_cfg['suggest_min_frames']}")
        else:
            self.b_suggest.set_label(f"Use {fmt_num(self.suggested, SCORE_DIGITS)}, suggested for you")
        self.b_suggest.set_sensitive(self.suggested is not None)

    def _record(self, score):
        """Recent face scores: suggested threshold = low percentile minus a
        margin, within the allowed range."""
        tc, g = self.suggest_cfg, self.gauge
        if score < g.tmin:
            return
        self.recent.append(score)
        del self.recent[:-tc["suggest_window_frames"]]
        if len(self.recent) >= tc["suggest_min_frames"]:
            import numpy as np
            low = float(np.percentile(self.recent, tc["suggest_percentile"]))
            # the continuous frames of this page score higher than the first
            # frames of a real unlock: wide margin and a cap on the suggestion
            top = min(g.tmax, tc["suggest_max"])
            self.suggested = round(min(max(low - tc["suggest_margin"], g.tmin), top), g.decimals)
        self._suggest_text()

    def _refresh_threshold(self):
        def work():
            try:
                res = self.app.client.status()
            except DaemonError:
                res = None
            GLib.idle_add(self._got_threshold, res)
        threading.Thread(target=work, daemon=True).start()

    def _got_threshold(self, res):
        a = self.app.cfg["auth"]
        if res is not None:
            self.saved_thr = res.get("threshold", self.saved_thr)
            self.gauge.set_range(res.get("threshold_min", a["threshold_min"]),
                                 res.get("threshold_max", a["threshold_max"]), self.saved_thr)
        self.saved_label.set_label(f"saved {fmt_num(self.saved_thr, SCORE_DIGITS)}")
        self.b_apply.set_sensitive(self.gauge.threshold != self.saved_thr)
        return False

    def _apply_threshold(self):
        v = self.gauge.threshold
        c = self.app.client
        d = PasswordDialog(self.app.cfg, f"Threshold {fmt_num(v, SCORE_DIGITS)}",
                           "The new threshold applies at once to unlock, sudo and "
                           "authorization dialogs. Confirm with your account password.",
                           "Apply", False, lambda pw: c.set_threshold(pw, v),
                           self._threshold_saved, "dialog-password-symbolic")
        d.present(self.app.win)

    def _threshold_saved(self, reply):
        self.saved_thr = reply.get("threshold", self.gauge.threshold)
        self.gauge.saved = self.saved_thr
        self.gauge.set_threshold(self.saved_thr, notify=False)
        self.gauge.queue_draw()
        self.saved_label.set_label(f"saved {fmt_num(self.saved_thr, SCORE_DIGITS)}")
        self.b_apply.set_sensitive(False)
        self.app.toast(f"Threshold set to {fmt_num(self.saved_thr, SCORE_DIGITS)}")
        self.app.overview.refresh()

    def start(self):
        self._refresh_threshold()
        self.job = None
        self.last_info = None
        self.shown = None
        self._set_chip("wait")
        self.latency.set_label("")
        self.card.stage.reset()
        self.gauge.value.jump(self.app.cfg["app"]["test"]["gauge_min"])
        self.card.set_status("starting" if self.app.engine_ready else "loading")

        def work():
            try:
                embs = self.app.client.embeddings()
                err = None
            except DaemonError:
                embs, err = [], "nodaemon"
            GLib.idle_add(self._got, embs, err)
        threading.Thread(target=work, daemon=True).start()

    def _got(self, embs, err):
        if not self.get_mapped():
            return False
        if err or not embs:
            self.card.set_status(err or "noenroll")
            return False
        self.job = Recognition(self.app.cfg, embs)
        self.app.run_job(self.job)
        self.on_status(self.app.camera_status())
        return False

    def stop(self):
        if self.job is not None and self.app.current_job() is self.job:
            self.app.run_job(None)
        self.job = None

    def on_status(self, status):
        if self.job is None:
            return
        self.card.set_status(status)
        if status != "live":
            self._apply("wait")

    def on_frame(self, info):
        if self.job is None:
            return
        self.card.set_status("live")
        self.card.stage.set_frame(info)
        self.last_info = info
        if info.score is not None and info.quality_ok:
            self._record(info.score)
        self._evaluate(info)
        if info.score is not None:
            self.gauge.value.set(info.score)
        elif info.face is None:
            self.gauge.value.set(self.app.cfg["app"]["test"]["gauge_min"])
        if info.latency_ms is not None:
            self.latency.set_label(f"{fmt_num(info.latency_ms, LATENCY_DIGITS)} ms per frame")

    def _evaluate(self, info, immediate=False):
        """Recognized with the threshold chosen on the bar (local preview)."""
        ok = info.quality_ok and info.score is not None and info.score >= self.gauge.threshold
        if hasattr(info, "forced"):
            ok = info.forced
        raw = "none" if info.face is None else ("ok" if ok else "fail")
        if raw != self.raw:
            self.raw, self.raw_n = raw, 0
        self.raw_n += 1
        if immediate or self.raw_n >= self.hold:
            self._apply(raw)

    def _apply(self, kind):
        if kind == self.shown:
            return
        self.shown = kind
        self._set_chip(kind)
        c = self.app.theme.c
        stage = self.card.stage
        stage.set_state({"ok": "ok", "fail": "fail"}.get(kind, "scan"))
        self.gauge.color.set({"ok": c["success"], "fail": c["fail"]}.get(kind, self.app.theme.accent))
        self._score_text(self.gauge.value.value)
