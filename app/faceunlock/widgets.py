"""Custom-drawn widgets: scanner illustration, camera stage, score gauge."""
import math

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Adw, Gdk, GLib, GObject, Gsk, Gtk  # noqa: E402

from . import draw  # noqa: E402
from .motion import Clock, Spring, animations_enabled  # noqa: E402
from .settings import MS_PER_S, mix, rgba, with_alpha  # noqa: E402
from .vision import LEFT_EYE, LEFT_MOUTH, NOSE, RIGHT_EYE, RIGHT_MOUTH  # noqa: E402

# lines between face landmarks (eyes and mouth towards the nose)
FACE_LINES = ((LEFT_EYE, NOSE), (RIGHT_EYE, NOSE), (NOSE, LEFT_MOUTH), (NOSE, RIGHT_MOUTH))
HERO_LINES = FACE_LINES + ((LEFT_MOUTH, RIGHT_MOUTH), (LEFT_EYE, RIGHT_EYE))

FILTERS = {"linear": Gsk.ScalingFilter.LINEAR, "trilinear": Gsk.ScalingFilter.TRILINEAR,
           "nearest": Gsk.ScalingFilter.NEAREST}


class Theme(GObject.Object):
    """Colors from the config, with the system accent always up to date."""
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.sm = Adw.StyleManager.get_default()
        self.sm.connect("notify::accent-color-rgba", lambda *a: self.refresh())
        self.refresh()

    def refresh(self):
        self.accent = self.sm.get_accent_color_rgba()
        self.c = {k: rgba(v, self.accent) for k, v in self.cfg["app"]["colors"].items()}
        self.emit("changed")


def _sweep_angle(t, motion):
    if not animations_enabled():
        return 0.0
    period = motion["sweep_period_ms"] / MS_PER_S
    return math.tau * ((t / period) % 1.0)


def _pulse(t, motion, phase=0.0):
    """0..1, slow breathing."""
    if not animations_enabled():
        return 1.0
    period = motion["pulse_period_ms"] / MS_PER_S
    return (1 + math.sin(math.tau * t / period - phase)) / 2


class ColorSpring:
    """Color transition with a spring (from the current color to the new one)."""

    def __init__(self, widget, spec, color):
        self.a = self.b = color
        self.t = Spring(widget, spec, 1.0)

    def get(self):
        return mix(self.a, self.b, max(0.0, min(self.t.value, 1.0)))

    def set(self, color, jump=False):
        if (color.red, color.green, color.blue, color.alpha) == \
                (self.b.red, self.b.green, self.b.blue, self.b.alpha):
            return
        self.a, self.b = self.get(), color
        self.t.jump(0.0)
        self.t.set(1.0, jump=jump)


class Scanner(Gtk.Widget):
    """Animated illustration of the main page (like the popup): rotating
    trail, light wave on the segments, breathing stylized face. When a face
    is enrolled, a green badge with a check mark appears."""

    def __init__(self, cfg, theme):
        super().__init__()
        self.cfg, self.theme = cfg, theme
        self.sc, self.mo = cfg["app"]["scanner"], cfg["app"]["motion"]
        self.st = cfg["app"]["style"]
        self.clock = Clock(self)
        self.badge = Spring(self, self.mo["success_spring"], 0.0)
        self.tick_done = Spring(self, self.mo["check_spring"], 0.0)
        self.enrolled = None
        theme.connect("changed", lambda *a: self.queue_draw())

    def set_enrolled(self, enrolled):
        if enrolled == self.enrolled:
            return
        first = self.enrolled is None
        self.enrolled = enrolled
        self.badge.set(1.0 if enrolled else 0.0)
        self.tick_done.jump(0.0)
        if enrolled:
            self.tick_done.set(1.0)
        if first and not self.get_mapped():
            self.badge.jump(1.0 if enrolled else 0.0)

    def do_measure(self, orientation, for_size):
        s = self.sc["hero_size_px"]
        return s, s, -1, -1

    def do_snapshot(self, s):
        w, h = self.get_width(), self.get_height()
        sc, c, t = self.sc, self.theme.c, self.clock.t
        cx, cy = w / 2, h / 2
        size = min(w, h)
        r = size * sc["hero_radius_ratio"]
        col = self.theme.accent
        draw.radial_halo(s, cx, cy, size / 2, with_alpha(col, self.st["halo_alpha"]),
                         draw.rect(0, 0, w, h))
        draw.fill_circle(s, cx, cy, r, c["stage_inner"])
        draw.ring(s, cx, cy, r, sc["track_width_px"], c["track"])
        head = _sweep_angle(t, self.mo)
        tail = self.mo["sweep_tail_fraction"]
        # outer segments: a light wave follows the trail
        n = sc["tick_count"]
        r1 = r + sc["tick_gap_px"]
        for i in range(n):
            ang = math.tau * i / n
            behind = (head - ang) % math.tau / math.tau
            lit = max(0.0, 1 - behind / tail) if behind < tail else 0.0
            ln = sc["tick_length_px"] + (sc["tick_lit_length_px"] - sc["tick_length_px"]) * lit
            draw.tick(s, cx, cy, ang, r1, r1 + ln, sc["tick_width_px"], mix(c["tick_off"], col, lit))
        draw.comet(s, cx, cy, r, sc["sweep_width_px"], head, tail, col,
                   sc["glow_blur_px"], sc["glow_alpha"])
        # stylized face: five dots that breathe in sequence
        pts = [(cx + x * r, cy + y * r) for x, y in sc["hero_face_points"]]
        line = Gsk.PathBuilder()
        for a, b in HERO_LINES:
            line.move_to(*pts[a])
            line.line_to(*pts[b])
        s.append_stroke(line.to_path(), draw.stroke(sc["track_width_px"] / 2), c["landmark_line"])
        for i, (x, y) in enumerate(pts):
            p = _pulse(t, self.mo, math.tau * i / len(pts))
            draw.glow_dot(s, x, y, sc["hero_dot_px"] / 2, sc["hero_dot_glow_px"] * p,
                          mix(c["landmark"], col, p), sc["glow_alpha"])
        bx, by = draw.polar(cx, cy, r, sc["badge_angle_rad"])
        draw.badge(s, bx, by, sc["hero_badge_px"], self.badge.value, self.tick_done.value,
                   sc["badge_check_width_px"] * sc["hero_badge_px"] / sc["badge_px"],
                   c["success"], c["badge_mark"], sc)


class CameraStage(Gtk.Widget):
    """IR preview with mask, face landmarks and segmented ring."""

    def __init__(self, cfg, theme, mode):
        super().__init__()
        self.cfg, self.theme, self.mode = cfg, theme, mode
        a = cfg["app"]
        self.sc, self.mo, self.pv, self.st = a["scanner"], a["motion"], a["preview"], a["style"]
        self.fw, self.fh = cfg["camera"]["width"], cfg["camera"]["height"]
        self.filter = FILTERS[self.pv["filter"]]
        mo = self.mo
        self.clock = Clock(self)
        self.texture = None
        self.video = Spring(self, mo["ui_spring"], 0.0)
        self.presence = Spring(self, mo["ui_spring"], 0.0)
        self.gx = Spring(self, mo["track_spring"], self.fw / 2)
        self.gy = Spring(self, mo["track_spring"], self.fh / 2)
        self.gr = Spring(self, mo["track_spring"], self.pv["guide_idle_ratio"] * self.fh)
        self.kps = None
        self.ring_color = ColorSpring(self, mo["color_spring"], theme.accent)
        self.check = Spring(self, mo["check_spring"], 0.0)
        self.scale = Spring(self, mo["success_spring"], 1.0)
        self.shake = Spring(self, mo["shake_spring"], 0.0)
        self.veil = Spring(self, mo["ui_spring"], 0.0)
        self.full = Spring(self, mo["color_spring"], 0.0)
        self.blocked = Spring(self, mo["ui_spring"], 0.0)
        self.badge = Spring(self, mo["success_spring"], 0.0)
        self.badge_check = Spring(self, mo["check_spring"], 0.0)
        # framing: digital zoom and center (frame coordinates)
        self.zoom = Spring(self, mo["view_spring"], 1.0)
        self.px = Spring(self, mo["view_spring"], self.fw / 2)
        self.py = Spring(self, mo["view_spring"], self.fh / 2)
        self.state = "scan"       # scan | ok | fail
        # enrollment
        e = cfg["app"]["enroll"]
        self.bins = e["bins"]
        self.fill = [Spring(self, mo["fill_spring"], 0.0) for _ in self.bins]
        self.pulse = [Spring(self, mo["fill_spring"], 0.0) for _ in self.bins]
        self.cur_x = Spring(self, mo["track_spring"], 0.0)
        self.cur_y = Spring(self, mo["track_spring"], 0.0)
        self.cur_on = Spring(self, mo["ui_spring"], 0.0)
        self.dir_min = e["direction_min_radius"]
        self._tick_map()
        theme.connect("changed", lambda *a: self._recolor())

    def _tick_map(self):
        """Each segment belongs to the closest pose group by angle; inside a
        group it lights up from the center towards the sides."""
        n = self.sc["tick_count"]
        angs = [math.atan2(b["pitch"], b["yaw"]) + math.pi / 2 for b in self.bins]
        owner = []
        for i in range(n):
            a = math.tau * i / n
            d = [(abs(math.remainder(a - angs[b], math.tau)), b) for b in range(1, len(self.bins))]
            owner.append(min(d) if d else (0.0, 0))
        self.ticks = []
        for i in range(n):
            dist, b = owner[i]
            group = sorted(o[0] for o in owner if o[1] == b)
            rank = group.index(dist)
            self.ticks.append((math.tau * i / n, b, rank, len(group)))

    def _recolor(self):
        self.set_state(self.state, force=True)

    # --- API ---
    def set_state(self, state, force=False):
        """scan (accent), ok (green), fail (yellow with a shake)."""
        if state == self.state and not force:
            return
        prev, self.state = self.state, state
        c = self.theme.c
        color = {"scan": self.theme.accent, "ok": c["success"], "fail": c["fail"]}[state]
        self.ring_color.set(color)
        if state == "ok" and prev != "ok":
            self.scale.jump(self.mo["success_scale_from"])
            self.scale.set(1.0)
        if state == "fail" and prev != "fail" and not force:
            self.shake.kick(self.mo["shake_velocity_px_s"])
        self.full.set(1.0 if state == "ok" else 0.0)
        if self.mode == "test":
            self.badge.set(1.0 if state == "ok" else 0.0)
            if state == "ok" and prev != "ok":
                self.badge_check.jump(0.0)
                self.badge_check.set(1.0)

    def set_success(self, on):
        """End of enrollment: full green ring and drawn check mark."""
        self.check.set(1.0 if on else 0.0)
        self.veil.set(1.0 if on else 0.0)
        if not on:
            self.check.jump(0.0)

    def reset(self):
        for f in self.fill + self.pulse:
            f.jump(0.0)
        self.check.jump(0.0)
        self.veil.jump(0.0)
        self.full.jump(0.0)
        self.set_state("scan")

    def set_blocked(self, blocked):
        """Blocking state (camera closed, paused...): ring hidden."""
        self.blocked.set(1.0 if blocked else 0.0)

    def set_live(self, live):
        self.video.set(1.0 if live else 0.0)
        if not live:
            self.set_face(None)

    def set_frame(self, info):
        img = info.img
        h, w = img.shape[:2]
        self.fw, self.fh = w, h
        self.texture = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.G8,
                                             GLib.Bytes.new(img.tobytes()), w)
        self.video.set(1.0)
        self.set_face(info.face)
        if self.mode == "enroll":
            for i, p in enumerate(info.progress):
                self.fill[i].set(p)
            if info.accepted is not None:
                self.pulse[info.accepted].jump(1.0)
                self.pulse[info.accepted].set(0.0)
            if info.pose is not None:
                self.cur_x.set(info.pose[0])
                self.cur_y.set(info.pose[1])
                self.cur_on.set(min(math.hypot(*info.pose) / self.dir_min, 1.0))
            else:
                self.cur_on.set(0.0)
        self.queue_draw()

    def set_face(self, face):
        pv = self.pv
        if face is None:
            self.presence.set(0.0)
            for sp, v in ((self.gx, self.fw / 2), (self.gy, self.fh / 2), (self.px, self.fw / 2),
                          (self.py, self.fh / 2), (self.zoom, 1.0),
                          (self.gr, pv["guide_idle_ratio"] * self.fh)):
                sp.set(v)
            return
        self.presence.set(1.0)
        if pv["follow_face"]:
            x1, y1, x2, y2 = face.box
            fx, fy = (x1 + x2) / 2, (y1 + y2) / 2
            self.gx.set(fx)
            self.gy.set(fy)
            r = face.size * pv["guide_face_ratio"]
            r = min(max(r, pv["guide_min_ratio"] * self.fh), pv["guide_max_ratio"] * self.fh)
            self.gr.set(r)
            self.zoom.set(min(max(pv["zoom_target_ratio"] * self.fh / r, 1.0), pv["zoom_max"]))
            self.px.set(fx)
            self.py.set(fy)
        if self.kps is None:
            self.kps = [[Spring(self, self.mo["track_spring"], float(v)) for v in p] for p in face.kps]
        for sp, p in zip(self.kps, face.kps):
            sp[0].set(float(p[0]))
            sp[1].set(float(p[1]))

    # --- measure: same aspect ratio as the camera ---
    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        mh = self.cfg["app"]["layout"]["stage_min_height_px"]
        aspect = self.fw / self.fh
        if orientation == Gtk.Orientation.HORIZONTAL:
            return int(mh * aspect), int(mh * aspect), -1, -1
        if for_size < 0:
            return mh, mh, -1, -1
        hh = max(int(for_size / aspect), mh)
        return hh, hh, -1, -1

    # --- drawing ---
    def do_snapshot(self, s):
        w, h = self.get_width(), self.get_height()
        sc, c, st, t = self.sc, self.theme.c, self.st, self.clock.t
        k = min(w / self.fw, h / self.fh) * max(self.zoom.value, 1.0)
        ox, oy = self._offset(w, self.fw * k, self.px.value * k), \
            self._offset(h, self.fh * k, self.py.value * k)
        vr = draw.rect(ox, oy, self.fw * k, self.fh * k)
        clip = Gsk.RoundedRect()
        clip.init_from_rect(draw.rect(0, 0, w, h), st["stage_radius_px"])
        s.push_rounded_clip(clip)
        col = self.ring_color.get()
        draw.radial_halo(s, w / 2, h / 2, max(w, h) / 2, with_alpha(col, st["halo_alpha"]),
                         draw.rect(0, 0, w, h))
        cx, cy = ox + self.gx.value * k, oy + self.gy.value * k
        r = self.gr.value * k
        v = max(0.0, min(self.video.value, 1.0))
        if self.texture is not None and v > 0:
            s.push_opacity(v)
            s.append_scaled_texture(self.texture, self.filter, vr)
            # mask: darkens outside the guide circle, feathered edge
            fe = self.pv["mask_feather_px"]
            big = draw.rect(-fe * 2, -fe * 2, w + fe * 4, h + fe * 4)
            b = Gsk.PathBuilder()
            b.add_rect(big)
            b.add_circle(draw.pt(cx, cy), r)
            s.push_blur(fe)
            s.push_fill(b.to_path(), Gsk.FillRule.EVEN_ODD)
            s.append_color(c["dim_outside"], big)
            s.pop()
            s.pop()
            if self.veil.value > 0:
                s.append_color(with_alpha(c["dim_outside"], min(self.veil.value, 1.0)),
                               draw.rect(0, 0, w, h))
            s.pop()
        vis = 1 - max(0.0, min(self.blocked.value, 1.0))
        if vis <= 0:
            s.pop()
            return
        s.push_opacity(vis)
        s.save()
        s.translate(draw.pt(cx + self.shake.value, cy))
        sk = self.scale.value
        s.scale(sk, sk)
        s.translate(draw.pt(-cx, -cy))
        draw.ring(s, cx, cy, r, sc["track_width_px"], c["track"])
        if self.mode == "enroll":
            self._draw_enroll(s, cx, cy, r, col, t)
        else:
            self._draw_test(s, cx, cy, r, col, t)
        self._draw_landmarks(s, ox, oy, k, col, t)
        draw.check(s, cx, cy, 2 * r * sc["check_size_ratio"], sc["check_width_px"],
                   self.check.value, col)
        s.restore()
        s.pop()
        s.pop()

    @staticmethod
    def _offset(view, size, focus):
        """Pan the image to center the focus point without showing the edges."""
        if size <= view:
            return (view - size) / 2
        return min(max(view / 2 - focus, view - size), 0.0)

    def _draw_landmarks(self, s, ox, oy, k, col, t):
        p = max(0.0, min(self.presence.value, 1.0)) * (1 - min(self.veil.value, 1.0))
        if self.kps is None or p <= 0:
            return
        sc, c = self.sc, self.theme.c
        pts = [(ox + a.value * k, oy + b.value * k) for a, b in self.kps]
        line = Gsk.PathBuilder()
        for a, b in FACE_LINES:
            line.move_to(*pts[a])
            line.line_to(*pts[b])
        s.append_stroke(line.to_path(), draw.stroke(sc["track_width_px"] / 2),
                        with_alpha(c["landmark_line"], p))
        for i, (x, y) in enumerate(pts):
            q = _pulse(t, self.mo, math.tau * i / len(pts))
            dot = with_alpha(mix(c["landmark"], col, q), p)
            draw.glow_dot(s, x, y, sc["landmark_radius_px"], sc["landmark_glow_px"], dot,
                          sc["glow_alpha"])

    def _draw_enroll(self, s, cx, cy, r, col, t):
        sc, c, mo = self.sc, self.theme.c, self.mo
        head = _sweep_angle(t, mo)
        searching = 1 - max(0.0, min(self.presence.value, 1.0))
        done = min(max(self.check.value, 0.0), 1.0)
        if searching > 0 and done <= 0:
            draw.comet(s, cx, cy, r, sc["sweep_width_px"], head, mo["sweep_tail_fraction"],
                       with_alpha(col, searching), sc["glow_blur_px"], sc["glow_alpha"])
        # center group: inner arc
        draw.arc_fill(s, cx, cy, r, sc["sweep_width_px"], self.fill[0].value, col)
        cur_ang = math.atan2(self.cur_y.value, self.cur_x.value) + math.pi / 2
        cur_on = max(0.0, min(self.cur_on.value, 1.0)) * (1 - done)
        r1 = r + sc["tick_gap_px"]
        base, lit_len = sc["tick_length_px"], sc["tick_lit_length_px"]
        for ang, b, rank, count in self.ticks:
            p = self.fill[b].value * count
            lit = max(0.0, min(p - rank, 1.0))
            d = abs(math.remainder(ang - cur_ang, math.tau))
            boost = cur_on * sc["tick_cursor_alpha"] * max(0.0, 1 - d / sc["tick_cursor_spread_rad"])
            pulse = max(0.0, self.pulse[b].value) * lit
            color = mix(mix(c["tick_off"], c["landmark"], boost), col, lit)
            ln = base + (lit_len - base) * (lit + pulse) + (lit_len - base) * boost
            draw.tick(s, cx, cy, ang, r1, r1 + ln, sc["tick_width_px"], color)

    def _draw_test(self, s, cx, cy, r, col, t):
        sc, mo = self.sc, self.mo
        full = max(0.0, min(self.full.value, 1.0))
        if full < 1:
            draw.comet(s, cx, cy, r, sc["sweep_width_px"], _sweep_angle(t, mo),
                       mo["sweep_tail_fraction"], with_alpha(col, 1 - full),
                       sc["glow_blur_px"], sc["glow_alpha"])
        if full > 0:
            s.push_blur(sc["glow_blur_px"])
            draw.ring(s, cx, cy, r, sc["sweep_width_px"] + sc["glow_blur_px"] / 2,
                      with_alpha(col, full * sc["glow_alpha"]))
            s.pop()
            draw.ring(s, cx, cy, r, sc["sweep_width_px"], with_alpha(col, full))
        bx, by = draw.polar(cx, cy, r, sc["badge_angle_rad"])
        c = self.theme.c
        draw.badge(s, bx, by, sc["badge_px"], self.badge.value, self.badge_check.value,
                   sc["badge_check_width_px"], c["success"], c["badge_mark"], sc)


class ScoreGauge(Gtk.Widget):
    """Live score bar with an adjustable threshold: the handle can be dragged
    (or moved with the arrow keys) within the allowed range and follows the
    value with a spring. on_threshold(value) is called on every change."""

    def __init__(self, cfg, theme, fmt):
        super().__init__()
        self.cfg, self.theme, self.fmt = cfg, theme, fmt
        self.tc = cfg["app"]["test"]
        mo = cfg["app"]["motion"]
        a = cfg["auth"]
        self.value = Spring(self, mo["gauge_spring"], self.tc["gauge_min"])
        self.color = ColorSpring(self, mo["color_spring"], theme.accent)
        self.threshold = a["match_threshold"]
        self.saved = self.threshold
        self.thumb = Spring(self, mo["track_spring"], self.threshold)
        self.tmin, self.tmax = a["threshold_min"], a["threshold_max"]
        self.decimals = a["threshold_decimals"]
        self.on_threshold = None
        self.set_hexpand(True)
        self.set_focusable(True)
        self.set_cursor_from_name("pointer")
        self.add_css_class("caption-text")
        self.set_tooltip_text("Drag to change the threshold")
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        self.add_controller(drag)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        self._x0 = 0.0
        theme.connect("changed", lambda *a: self.queue_draw())

    # --- threshold ---
    def set_range(self, tmin, tmax, saved):
        self.tmin, self.tmax, self.saved = tmin, tmax, saved
        self.set_threshold(saved, notify=False)
        self.queue_draw()

    def set_threshold(self, v, notify=True):
        v = round(min(max(v, self.tmin), self.tmax), self.decimals)
        if v == self.threshold and notify:
            return
        self.threshold = v
        self.thumb.set(v)
        self.queue_draw()
        if notify and self.on_threshold:
            self.on_threshold(v)

    def _value_at(self, x):
        lo, hi = self.tc["gauge_min"], self.tc["gauge_max"]
        w = max(self.get_width() - 2 * self.tc["thumb_radius_px"], 1)
        return lo + (x - self.tc["thumb_radius_px"]) / w * (hi - lo)

    def _drag_begin(self, g, x, y):
        self.grab_focus()
        self._x0 = x
        self.set_threshold(self._value_at(x))

    def _drag_update(self, g, dx, dy):
        self.set_threshold(self._value_at(self._x0 + dx))

    def _key(self, ctl, keyval, code, state):
        step = 10 ** -self.decimals
        d = {Gdk.KEY_Left: -step, Gdk.KEY_Down: -step, Gdk.KEY_Right: step, Gdk.KEY_Up: step}
        if keyval in d:
            self.set_threshold(self.threshold + d[keyval])
            return True
        return False

    # --- drawing ---
    def frac(self, x):
        lo, hi = self.tc["gauge_min"], self.tc["gauge_max"]
        return max(0.0, min((x - lo) / (hi - lo), 1.0))

    def _bar_height(self):
        return max(self.tc["gauge_height_px"], self.tc["thumb_radius_px"]) + \
            2 * self.tc["thumb_radius_px"]

    def _labels(self):
        return (self.fmt(self.tc["gauge_min"]), f"threshold {self.fmt(self.thumb.value)}",
                self.fmt(self.tc["gauge_max"]))

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.VERTICAL:
            lh = self.create_pango_layout(self._labels()[0]).get_pixel_size()[1]
            hh = self._bar_height() + self.tc["gauge_label_gap_px"] + lh
            return hh, hh, -1, -1
        return 0, 0, -1, -1

    def do_snapshot(self, s):
        tc, c, sc = self.tc, self.theme.c, self.cfg["app"]["scanner"]
        tr = tc["thumb_radius_px"]
        w = self.get_width() - 2 * tr          # the handle stays inside the sides
        gh = tc["gauge_height_px"]
        s.save()
        s.translate(draw.pt(tr, 0))
        y = (self._bar_height() - gh) / 2
        track = Gsk.RoundedRect()
        track.init_from_rect(draw.rect(0, y, w, gh), gh / 2)
        s.push_rounded_clip(track)
        s.append_color(c["gauge_track"], draw.rect(0, y, w, gh))
        r0, r1 = w * self.frac(self.tmin), w * self.frac(self.tmax)
        s.append_color(c["gauge_range"], draw.rect(r0, y, r1 - r0, gh))
        fw = w * self.frac(self.value.value)
        col = self.color.get()
        if fw > 0:
            s.append_linear_gradient(draw.rect(0, y, fw, gh), draw.pt(0, y), draw.pt(fw, y),
                                     draw.stops([(0, with_alpha(col, sc["glow_alpha"])), (1, col)]))
        s.pop()
        cy = y + gh / 2
        if abs(self.saved - self.thumb.value) > 10 ** -(self.decimals + 1):
            sx = w * self.frac(self.saved)
            b = Gsk.PathBuilder()
            b.move_to(sx, cy - tr)
            b.line_to(sx, cy + tr)
            s.append_stroke(b.to_path(), draw.stroke(tc["gauge_mark_px"]), c["saved_mark"])
        tx = w * self.frac(self.thumb.value)
        draw.glow_dot(s, tx, cy, tr, sc["glow_blur_px"], col, sc["glow_alpha"])
        draw.fill_circle(s, tx, cy, tr - tc["thumb_ring_px"], c["thumb"])
        ly = self._bar_height() + tc["gauge_label_gap_px"]
        lo, mid, hi = (self.create_pango_layout(t) for t in self._labels())
        wl, wm, wh = (lay.get_pixel_size()[0] for lay in (lo, mid, hi))
        xm = min(max(tx - wm / 2, wl), w - wh - wm)
        for lay, x in ((lo, 0), (mid, xm), (hi, w - wh)):
            s.save()
            s.translate(draw.pt(x, ly))
            s.append_layout(lay, c["threshold_mark"] if lay is mid else c["gauge_label"])
            s.restore()
        s.restore()
