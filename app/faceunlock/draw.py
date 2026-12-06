"""Scanner drawing primitives (Gsk), shared by the illustration and the camera.

Angles: radians, clockwise from 12 o'clock (like GSK conic gradients).
"""
import math

import gi

gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Graphene, Gsk  # noqa: E402

from .settings import with_alpha  # noqa: E402

TRANSPARENT = Gdk.RGBA(red=0, green=0, blue=0, alpha=0)


def pt(x, y):
    return Graphene.Point().init(x, y)


def rect(x, y, w, h):
    return Graphene.Rect().init(x, y, w, h)


def polar(cx, cy, r, ang):
    return cx + r * math.sin(ang), cy - r * math.cos(ang)


def circle(cx, cy, r):
    b = Gsk.PathBuilder()
    b.add_circle(pt(cx, cy), r)
    return b.to_path()


def stroke(width, dash=None):
    s = Gsk.Stroke.new(width)
    s.set_line_cap(Gsk.LineCap.ROUND)
    s.set_line_join(Gsk.LineJoin.ROUND)
    if dash:
        s.set_dash(dash)
    return s


def stops(pairs):
    out = []
    for off, color in pairs:
        c = Gsk.ColorStop()
        c.offset = off
        c.color = color
        out.append(c)
    return out


def ring(s, cx, cy, r, width, color):
    s.append_stroke(circle(cx, cy, r), stroke(width), color)


def fill_circle(s, cx, cy, r, color):
    s.append_fill(circle(cx, cy, r), Gsk.FillRule.WINDING, color)


def glow_dot(s, x, y, r, glow, color, glow_alpha):
    if glow > 0:
        s.push_blur(glow)
        fill_circle(s, x, y, r + glow / 2, with_alpha(color, glow_alpha))
        s.pop()
    fill_circle(s, x, y, r, color)


def arc_fill(s, cx, cy, r, width, frac, color, start=0.0):
    """Arc from start covering frac of a turn (conic with hard stops)."""
    if frac <= 0:
        return
    frac = min(frac, 1.0)
    s.push_stroke(circle(cx, cy, r), stroke(width))
    s.append_conic_gradient(rect(cx - r - width, cy - r - width, 2 * (r + width), 2 * (r + width)),
                            pt(cx, cy), math.degrees(start),
                            stops([(0, color), (frac, color), (frac, TRANSPARENT), (1, TRANSPARENT)]))
    s.pop()


def comet(s, cx, cy, r, width, head, tail, color, glow, glow_alpha):
    """Rotating trail: bright head at `head`, fading tail `tail` turns long."""
    def body(w, c):
        s.push_stroke(circle(cx, cy, r), stroke(w))
        s.append_conic_gradient(rect(cx - r - w, cy - r - w, 2 * (r + w), 2 * (r + w)),
                                pt(cx, cy), math.degrees(head),
                                stops([(0, TRANSPARENT), (1 - tail, TRANSPARENT),
                                       (1, c)]))
        s.pop()
        hx, hy = polar(cx, cy, r, head)
        fill_circle(s, hx, hy, w / 2, c)
    if glow > 0:
        s.push_blur(glow)
        body(width + glow / 2, with_alpha(color, glow_alpha))
        s.pop()
    body(width, color)


def tick(s, cx, cy, ang, r1, r2, width, color):
    x1, y1 = polar(cx, cy, r1, ang)
    x2, y2 = polar(cx, cy, r2, ang)
    b = Gsk.PathBuilder()
    b.move_to(x1, y1)
    b.line_to(x2, y2)
    s.append_stroke(b.to_path(), stroke(width), color)


CHECK_POINTS = []      # from the config (app.scanner.check_points), see setup()


def setup(cfg):
    CHECK_POINTS[:] = [tuple(p) for p in cfg["app"]["scanner"]["check_points"]]


def check(s, cx, cy, size, width, progress, color):
    """Check mark drawn as a stroke: progress 0..1 of its length."""
    if progress <= 0:
        return
    pts = [(cx + x * size, cy + y * size) for x, y in CHECK_POINTS]
    length = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
    b = Gsk.PathBuilder()
    b.move_to(*pts[0])
    for p in pts[1:]:
        b.line_to(*p)
    vis = length * min(progress, 1.0)
    s.append_stroke(b.to_path(), stroke(width, dash=[vis, length + width]), color)


def radial_halo(s, cx, cy, r, color, bounds):
    s.append_radial_gradient(bounds, pt(cx, cy), r, r, 0, 1,
                             stops([(0, color), (1, with_alpha(color, 0))]))


def badge(s, x, y, radius, scale, progress, width, color, mark, sc):
    """Round badge with a check mark: it appears with a spring (scale) and the
    check mark is drawn as a stroke (progress)."""
    if scale <= 0:
        return
    s.save()
    s.translate(pt(x, y))
    s.scale(scale, scale)
    glow_dot(s, 0, 0, radius, sc["glow_blur_px"], color, sc["glow_alpha"])
    check(s, 0, 0, radius * 2 * sc["badge_check_ratio"], width, progress, mark)
    s.restore()
