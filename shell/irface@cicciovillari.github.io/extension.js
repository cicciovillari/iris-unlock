// Face unlock (irface) for GNOME Shell 50.
//
// 1. Animated popup: it grows from the top edge, below the camera, at every
//    face scan (sudo, authorization dialogs, lock screen). Events arrive in
//    real time from the irfaced daemon ("watch" command), including the
//    face landmarks seen by the camera.
// 2. Lock screen: the gdm-irface PAM service runs in the background next
//    to the password, like the fingerprint reader; the scan also starts when
//    the screen wakes up, without pressing keys. Below the clock there is a
//    badge with the face state.
// 3. Smooth unlock: GNOME enables all extensions again at the moment the
//    lock screen slides away (~1.5 s shell freeze); here we wait for the end
//    of the animation and enable them one per frame.
//
// All settings come from /etc/irface/config.yaml (ui section).

import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as Batch from 'resource:///org/gnome/shell/gdm/batch.js';
import * as AuthPrompt from 'resource:///org/gnome/shell/gdm/authPrompt.js';
import * as GdmUtil from 'resource:///org/gnome/shell/gdm/util.js';
import * as LoginManager from 'resource:///org/gnome/shell/misc/loginManager.js';
import * as UnlockDialog from 'resource:///org/gnome/shell/ui/unlockDialog.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {ExtensionState} from 'resource:///org/gnome/shell/misc/extensionUtils.js';

const CONFIG_PATH = '/etc/irface/config.yaml';
const YAML_TO_JSON = 'import json,sys,yaml;print(json.dumps(yaml.safe_load(open(sys.argv[1]))))';
const MS_PER_S = 1000;
const US_PER_MS = 1000;
const TAU = 2 * Math.PI;
const OPACITY_FULL = 255;

// glyph shapes, in units of the scanner radius
const GLYPH_CHECK = [[-0.42, 0.02], [-0.12, 0.32], [0.45, -0.3]];
const GLYPH_BANG = {top: -0.38, bottomFrom: -0.38, bottomTo: 0.1, dot: 0.32};
const GLYPH_IDLE = {sx: 0.72, sy: 0.9, head: 0.62, eyeDx: 0.22, eyeY: -0.12,
    smileY: 0.08, smileR: 0.22, smileFrom: 0.15, smileTo: 0.85};

// official GNOME accent palette (org.gnome.desktop.interface accent-color)
const GNOME_ACCENTS = {
    blue: '#3584e4', teal: '#2190a4', green: '#3a944a', yellow: '#c88800',
    orange: '#ed5b00', red: '#e62d42', pink: '#d56199', purple: '#9141ac', slate: '#6f8396',
};

const DEBUG_IFACE = `
<node>
  <interface name="io.github.cicciovillari.FaceUnlock.Popup">
    <method name="Event"><arg type="s" direction="in" name="json"/></method>
    <method name="Screenshot"><arg type="s" direction="in" name="path"/></method>
    <method name="ScreenshotFull"><arg type="s" direction="in" name="path"/></method>
    <method name="Lock"/>
    <method name="ShowPrompt"/>
    <method name="Unlock"/>
    <method name="Type"><arg type="s" direction="in" name="text"/></method>
    <method name="Probe"><arg type="s" direction="out" name="json"/></method>
    <method name="Keys"><arg type="s" direction="in" name="spec"/></method>
    <method name="NoFace"><arg type="b" direction="in" name="off"/></method>
    <method name="Retry"/>
  </interface>
</node>`;

const nowMs = () => GLib.get_monotonic_time() / US_PER_MS;
const clamp01 = x => Math.min(1, Math.max(0, x));
const lerp = (a, b, t) => a + (b - a) * t;
const easeInCubic = t => t * t * t;
const easeOutCubic = t => 1 - (1 - t) ** 3;
// acceleration with a small initial pull back (anticipation), c = strength
const easeInBack = (t, c) => (c + 1) * t * t * t - c * t * t;

// point on the edge of a w x h pill (centered at the origin) grown by off,
// parameter u in [0,1) along the perimeter; returns [x, y, nx, ny]
function pillPoint(u, w, h, off) {
    const r = h / 2, straight = Math.max(0, w - h);
    const arc = Math.PI * r;
    const total = 2 * straight + 2 * arc;
    let d = ((u % 1) + 1) % 1 * total;
    const R = r + off;
    if (d < straight)
        return [-straight / 2 + d, -R, 0, -1];
    d -= straight;
    if (d < arc) {
        const a = -Math.PI / 2 + d / r;
        return [straight / 2 + R * Math.cos(a), R * Math.sin(a), Math.cos(a), Math.sin(a)];
    }
    d -= arc;
    if (d < straight)
        return [straight / 2 - d, R, 0, 1];
    d -= straight;
    const a = Math.PI / 2 + d / r;
    return [-straight / 2 + R * Math.cos(a), R * Math.sin(a), Math.cos(a), Math.sin(a)];
}

// cyclic color along a palette
function paletteAt(colors, u) {
    const n = colors.length;
    const x = (((u % 1) + 1) % 1) * n;
    const i = Math.floor(x);
    return mixColor(colors[i % n], colors[(i + 1) % n], x - i);
}

function parseColor(str) {
    str = str.trim();
    let m = str.match(/^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i);
    if (m)
        return [...m.slice(1).map(h => parseInt(h, 16) / 255), 1];
    m = str.match(/^rgba?\(([^)]+)\)$/i);
    if (m) {
        const p = m[1].split(',').map(Number);
        return [p[0] / 255, p[1] / 255, p[2] / 255, p.length > 3 ? p[3] : 1];
    }
    return [1, 1, 1, 1];
}

const mixColor = (a, b, t) => a.map((v, i) => lerp(v, b[i], t));
const cssColor = c => `rgba(${Math.round(c[0] * 255)}, ${Math.round(c[1] * 255)}, ${Math.round(c[2] * 255)}, ${c[3]})`;

function accentColor() {
    const settings = new Gio.Settings({schema_id: 'org.gnome.desktop.interface'});
    const name = settings.get_string('accent-color');
    return parseColor(GNOME_ACCENTS[name] ?? GNOME_ACCENTS.blue);
}

// step response of a damped spring (mass, stiffness, damping)
function spring(tS, stiffness, damping, mass) {
    if (tS <= 0)
        return 0;
    const w0 = Math.sqrt(stiffness / mass);
    if (damping < 1) {
        const wd = w0 * Math.sqrt(1 - damping * damping);
        return 1 - Math.exp(-damping * w0 * tS) *
            (Math.cos(wd * tS) + (damping * w0 / wd) * Math.sin(wd * tS));
    }
    return 1 - Math.exp(-w0 * tS) * (1 + w0 * tS);
}

function loadConfig() {
    return new Promise((resolve, reject) => {
        const proc = Gio.Subprocess.new(['python3', '-c', YAML_TO_JSON, CONFIG_PATH],
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE);
        proc.communicate_utf8_async(null, null, (p, res) => {
            try {
                const [, out] = p.communicate_utf8_finish(res);
                resolve(JSON.parse(out));
            } catch (e) {
                reject(e);
            }
        });
    });
}

// laptop panel (the one with the camera), otherwise the primary monitor
function targetMonitor(which) {
    const lm = Main.layoutManager;
    if (which === 'builtin') {
        const mm = global.backend.get_monitor_manager();
        const builtin = mm.get_monitors().find(m => m.is_builtin());
        if (builtin) {
            const index = mm.get_monitor_for_connector(builtin.get_connector());
            if (index >= 0 && lm.monitors[index])
                return lm.monitors[index];
        }
    }
    return lm.primaryMonitor;
}

const scannerColors = cfg => ({
    success: parseColor(cfg.success_color),
    fail: parseColor(cfg.fail_color),
    border: parseColor(cfg.border),
    track: [1, 1, 1, cfg.track_alpha],
    flash: parseColor(cfg.flash_color),
});

const firstName = () => GLib.get_real_name().split(' ')[0] || GLib.get_user_name();

// Face scanner (ring, idle face or real landmarks, check mark /
// exclamation mark): the same drawing in the popup and in the lock screen
// badge. sizePx = side in logical pixels; settings from ui.popup.
class Scanner {
    constructor(cfg, colors, scale, sizePx) {
        this._c = cfg;
        this._colors = colors;
        this._scale = scale;
        this._size = sizePx;
        this.reset(colors.success);
    }

    // idle = waiting, no scan: only the idle face, no rotating arc
    reset(accent, idle = false) {
        this.accent = accent;
        this.idle = idle;
        this.result = null;
        this.target = {face: null, progress: 0};
        this.cur = {face: null, progress: 0};
    }

    setFrame(face, progress) {
        this.target.face = face ?? null;
        this.target.progress = progress ?? 0;
    }

    setResult(kind) {
        if (kind === 'ok')
            this.target.progress = 1;
        this.result = {kind, t: nowMs()};
    }

    // smooth tracking of progress and face landmarks
    step(dt) {
        const k = 1 - Math.exp(-dt / this._c.smoothing_ms);
        this.cur.progress += (this.target.progress - this.cur.progress) * k;
        const tf = this.target.face;
        if (!tf)
            return;
        if (!this.cur.face) {
            this.cur.face = JSON.parse(JSON.stringify(tf));
            return;
        }
        this.cur.face.kps = this.cur.face.kps.map((p, i) =>
            [lerp(p[0], tf.kps[i][0], k), lerp(p[1], tf.kps[i][1], k)]);
        this.cur.face.box = this.cur.face.box.map((v, i) => lerp(v, tf.box[i], k));
    }

    // color change through a bright flash, instead of a dull mix
    stateColor(t) {
        if (!this.result)
            return this.accent;
        const target = this.result.kind === 'ok' ? this._colors.success : this._colors.fail;
        const q = clamp01((t - this.result.t) / this._c.content_fade_ms);
        const flash = this._colors.flash;
        return q < 0.5 ? mixColor(this.accent, flash, 2 * q) : mixColor(flash, target, 2 * q - 1);
    }

    // bounce on success (scale factor)
    bounce(t) {
        const c = this._c;
        if (this.result?.kind !== 'ok')
            return 1;
        const s = (t - this.result.t) / MS_PER_S;
        return 1 + c.success_bounce * Math.exp(-s * c.spring_damping * Math.sqrt(c.spring_stiffness)) *
            Math.sin(s * Math.sqrt(c.spring_stiffness));
    }

    // animation finished (nothing to redraw until an event arrives)
    settled(t) {
        const c = this._c;
        if (!this.result)
            return false;
        const tail = Math.max(c.check_ms, c.success_pulse_ms, c.content_fade_ms, c.bounce_settle_ms);
        return t - this.result.t > tail;
    }

    paint(area) {
        const c = this._c;
        const t = nowMs();
        const cr = area.get_context();
        const [w, h] = area.get_surface_size();
        const u = w / (this._size * this._scale);   // units -> surface pixels
        const cx = w / 2, cy = h / 2;
        const lw = c.ring_width_px * this._scale * u;
        const R = Math.min(w, h) / 2 - lw;
        const color = this.stateColor(t);
        const res = this.result;
        const resP = res ? clamp01((t - res.t) / c.check_ms) : 0;
        cr.setLineCap(Cairo.LineCap.ROUND);
        cr.setLineJoin(Cairo.LineJoin.ROUND);

        // inner glow
        const glow = new Cairo.RadialGradient(cx, cy, 0, cx, cy, R);
        glow.addColorStopRGBA(0, color[0], color[1], color[2], c.inner_glow_alpha);
        glow.addColorStopRGBA(1, color[0], color[1], color[2], 0);
        cr.setSource(glow);
        cr.arc(cx, cy, R, 0, TAU);
        cr.fill();

        // track
        cr.setLineWidth(lw);
        cr.setSourceRGBA(...this._colors.track);
        cr.arc(cx, cy, R, 0, TAU);
        cr.stroke();

        // face: real landmarks from the camera, or a breathing idle face
        const faceAlpha = res ? 1 - resP : 1;
        cr.save();
        cr.arc(cx, cy, R - lw, 0, TAU);
        cr.clip();
        if (this.cur.face && faceAlpha > 0)
            this._paintFace(cr, cx, cy, R, u, color, faceAlpha);
        else if (!res)
            this._paintIdleFace(cr, cx, cy, R, u, color, t);

        // scan line
        if (!res && !this.idle) {
            const s = (t % c.sweep_period_ms) / c.sweep_period_ms;
            const y = cy - R + 2 * R * (0.5 - 0.5 * Math.cos(TAU * s));
            const g = new Cairo.LinearGradient(cx - R, y, cx + R, y);
            g.addColorStopRGBA(0, color[0], color[1], color[2], 0);
            g.addColorStopRGBA(0.5, color[0], color[1], color[2], c.scanline_alpha);
            g.addColorStopRGBA(1, color[0], color[1], color[2], 0);
            cr.setSource(g);
            cr.setLineWidth(lw * c.scanline_width);
            cr.moveTo(cx - R, y);
            cr.lineTo(cx + R, y);
            cr.stroke();
        }
        cr.restore();

        // rotating comet arc
        if (!res && !this.idle) {
            const head = TAU * ((t % c.sweep_period_ms) / c.sweep_period_ms) - Math.PI / 2;
            const len = TAU * c.sweep_arc;
            const n = c.sweep_segments;
            cr.setLineWidth(lw);
            for (let i = 0; i < n; i++) {
                const a0 = head - len * (i + 1) / n, a1 = head - len * i / n;
                cr.setSourceRGBA(color[0], color[1], color[2], (1 - i / n) ** 2);
                cr.arc(cx, cy, R, a0, a1);
                cr.stroke();
            }
        }

        // progress (recognized frames) and full ring on the result
        const prog = res ? lerp(this.cur.progress, 1, easeOutCubic(resP)) : this.cur.progress;
        if (prog > 0) {
            cr.setLineWidth(lw);
            cr.setSourceRGBA(...color.slice(0, 3), 1);
            cr.arc(cx, cy, R, -Math.PI / 2, -Math.PI / 2 + TAU * prog);
            cr.stroke();
        }

        if (res?.kind === 'ok') {
            // expanding wave
            const s = clamp01((t - res.t) / c.success_pulse_ms);
            cr.setLineWidth(lw * (1 - s));
            cr.setSourceRGBA(...color.slice(0, 3), (1 - s) * c.success_pulse_alpha);
            cr.arc(cx, cy, R * lerp(c.success_pulse_from, 1, easeOutCubic(s)), 0, TAU);
            cr.stroke();
            // drawn check mark
            const pts = GLYPH_CHECK.map(([x, y]) => [cx + x * R, cy + y * R]);
            const seg1 = Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]);
            const seg2 = Math.hypot(pts[2][0] - pts[1][0], pts[2][1] - pts[1][1]);
            const drawn = easeOutCubic(resP) * (seg1 + seg2);
            cr.setLineWidth(lw * c.glyph_stroke);
            cr.setSourceRGBA(...color.slice(0, 3), 1);
            cr.moveTo(...pts[0]);
            if (drawn <= seg1) {
                const f = drawn / seg1;
                cr.lineTo(lerp(pts[0][0], pts[1][0], f), lerp(pts[0][1], pts[1][1], f));
            } else {
                const f = (drawn - seg1) / seg2;
                cr.lineTo(...pts[1]);
                cr.lineTo(lerp(pts[1][0], pts[2][0], f), lerp(pts[1][1], pts[2][1], f));
            }
            cr.stroke();
        } else if (res?.kind === 'fail') {
            // exclamation mark fading in
            cr.setSourceRGBA(...color.slice(0, 3), easeOutCubic(resP));
            cr.setLineWidth(lw * c.glyph_stroke);
            cr.moveTo(cx, cy + R * GLYPH_BANG.top);
            cr.lineTo(cx, cy + R * lerp(GLYPH_BANG.bottomFrom, GLYPH_BANG.bottomTo, easeOutCubic(resP)));
            cr.stroke();
            cr.arc(cx, cy + R * GLYPH_BANG.dot, lw, 0, TAU);
            cr.fill();
        }
        cr.$dispose();
    }

    _paintFace(cr, cx, cy, R, u, color, alpha) {
        const c = this._c;
        const f = this.cur.face;
        const xs = f.kps.map(p => p[0]), ys = f.kps.map(p => p[1]);
        const x1 = Math.min(...xs), x2 = Math.max(...xs), y1 = Math.min(...ys), y2 = Math.max(...ys);
        const scale = (2 * R * c.face_fill) / Math.max(x2 - x1, y2 - y1);
        const fx = (x1 + x2) / 2, fy = (y1 + y2) / 2;
        const pts = f.kps.map(([x, y]) => [cx + (x - fx) * scale, cy + (y - fy) * scale]);
        const [le, re, no, lm, rm] = pts;
        // mesh: eyes, nose, mouth
        cr.setLineWidth(c.mesh_line_px * this._scale * u);
        cr.setSourceRGBA(...color.slice(0, 3), c.mesh_alpha * alpha);
        for (const [a, b] of [[le, re], [le, no], [re, no], [no, lm], [no, rm], [lm, rm], [le, lm], [re, rm]]) {
            cr.moveTo(...a);
            cr.lineTo(...b);
        }
        cr.stroke();
        for (const p of pts) {
            const g = new Cairo.RadialGradient(p[0], p[1], 0, p[0], p[1], c.dot_glow_px * this._scale * u);
            g.addColorStopRGBA(0, color[0], color[1], color[2], c.dot_glow_alpha * alpha);
            g.addColorStopRGBA(1, color[0], color[1], color[2], 0);
            cr.setSource(g);
            cr.arc(p[0], p[1], c.dot_glow_px * this._scale * u, 0, TAU);
            cr.fill();
            cr.setSourceRGBA(1, 1, 1, alpha);
            cr.arc(p[0], p[1], c.dot_px * this._scale * u, 0, TAU);
            cr.fill();
        }
    }

    _paintIdleFace(cr, cx, cy, R, u, color, t) {
        const c = this._c;
        const g = GLYPH_IDLE;
        const wave = (Math.sin(TAU * t / c.sweep_period_ms) + 1) / 2;
        cr.setSourceRGBA(...color.slice(0, 3), c.idle_face_alpha * lerp(c.border_glow_min, 1, wave));
        cr.setLineWidth(c.idle_line_px * this._scale * u);
        cr.save();
        cr.translate(cx, cy);
        cr.scale(g.sx, g.sy);
        cr.arc(0, 0, R * g.head, 0, TAU);
        cr.restore();
        cr.stroke();
        for (const dx of [-g.eyeDx, g.eyeDx]) {
            cr.arc(cx + dx * R, cy + g.eyeY * R, c.dot_px * this._scale * u, 0, TAU);
            cr.fill();
        }
        cr.arc(cx, cy + g.smileY * R, R * g.smileR, g.smileFrom * Math.PI, g.smileTo * Math.PI);
        cr.stroke();
    }

}

const Popup = GObject.registerClass(
class IrfacePopup extends St.Widget {
    _init(cfg) {
        super._init({reactive: false, visible: false, layout_manager: new Clutter.FixedLayout()});
        this._c = cfg;
        this._scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        this._colors = scannerColors(cfg);
        this._sc = new Scanner(cfg, this._colors, this._scale, cfg.scanner_px);

        this._aura = new St.DrawingArea();
        this._aura.connect('repaint', area => this._paintAura(area));
        this.add_child(this._aura);
        // three layers with the same shape: black shadow (fixed style), halo in
        // the state color (pulses with opacity) and glass with border. This way
        // the shadow blur is not recomputed at every frame.
        this._shadowLayer = new St.Widget();
        this._haloLayer = new St.Widget();
        this._tint = new St.Widget();
        for (const a of [this._shadowLayer, this._haloLayer, this._tint])
            this.add_child(a);
        this._styleCache = new Map();

        this._clip = new St.Widget({clip_to_allocation: true, layout_manager: new Clutter.FixedLayout()});
        this.add_child(this._clip);

        const px = v => v * this._scale;
        this._content = new St.BoxLayout({
            width: px(cfg.width_px),
            height: px(cfg.height_px),
            style: `padding: 0 ${cfg.padding_px}px; spacing: ${cfg.gap_px}px;`,
        });
        this._content.set_pivot_point(0.5, 0.5);
        this._scanner = new St.DrawingArea({
            width: px(cfg.scanner_px),
            height: px(cfg.scanner_px),
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._scanner.set_pivot_point(0.5, 0.5);
        this._scanner.connect('repaint', area => this._sc.paint(area));
        const texts = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, y_align: Clutter.ActorAlign.CENTER, x_expand: true});
        this._title = new St.Label({
            style: `font-size: ${cfg.font_title_pt}pt; font-weight: bold; color: ${cfg.text_color};`,
        });
        this._sub = new St.Label({
            style: `font-size: ${cfg.font_sub_pt}pt; color: ${cfg.subtext_color};`,
        });
        texts.add_child(this._title);
        texts.add_child(this._sub);
        this._content.add_child(this._scanner);
        this._content.add_child(texts);
        this._clip.add_child(this._content);
        this._fx = new St.DrawingArea();
        this._fx.connect('repaint', area => this._paintFx(area));
        this._clip.add_child(this._fx);

        this._timeline = new Clutter.Timeline({actor: this, duration: MS_PER_S, repeat_count: -1});
        this._timeline.connect('new-frame', () => this._tick());
        // the animation loop must not outlive the popup (disable)
        this.connect('destroy', () => {
            this._timeline.stop();
            this._timeline.run_dispose();
            this._timeline = null;
        });
        Main.layoutManager.uiGroup.add_child(this);
        this._phase = 'hidden';
    }

    // ---- events from the daemon ----
    handle(msg) {
        const ev = msg.event;
        const c = this._c;
        if (ev === 'start') {
            this._open(msg.service);
            return;
        }
        if (this._phase === 'hidden' || this._result)
            return;
        if (ev === 'cancel') {
            this._phase = 'closing';
            this._tc = nowMs();
            return;
        }
        if (ev === 'face') {
            this._setText(c.titles.face, null);
        } else if (ev === 'frame') {
            this._sc.setFrame(msg.face, msg.progress);
        } else if (ev === 'ok') {
            this._sc.setResult('ok');
            this._sparks = Array.from({length: c.sparks}, () => ({
                u: Math.random(),
                speed: lerp(c.spark_speed_min, 1, Math.random()),
                size: lerp(c.spark_speed_min, 1, Math.random()),
            }));
            this._setText(c.titles.ok.replace('{name}', firstName()), null);
        } else if (ev.startsWith('fail')) {
            this._sc.setResult('fail');
            this._setText(c.titles[ev] ?? c.titles['fail:nomatch'], c.subtitles.fail);
        }
    }

    _open(service) {
        const c = this._c;
        const t = nowMs();
        if (this._phase === 'open')
            return;
        this._phase = 'open';
        this._t0 = t;
        this._last = t;
        this._sparks = [];
        this._accent = c.scan_color === 'accent' ? accentColor() : parseColor(c.scan_color);
        this._sc.reset(this._accent);
        this._title.text = c.titles.start;
        this._sub.text = c.subtitles[service] ?? '';
        this._monitor = targetMonitor(c.monitor);
        this.visible = true;
        Main.layoutManager.uiGroup.set_child_above_sibling(this, null);
        this._timeline.start();
        this._tick();
    }

    _setText(title, sub) {
        const fade = this._c.content_fade_ms / 2;
        for (const [label, text] of [[this._title, title], [this._sub, sub]]) {
            if (text === null || label.text === text)
                continue;
            label.remove_all_transitions();
            label.ease({
                opacity: 0,
                duration: fade,
                mode: Clutter.AnimationMode.EASE_IN_QUAD,
                onComplete: () => {
                    label.text = text;
                    label.ease({opacity: OPACITY_FULL, duration: fade, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
                },
            });
        }
    }

    // ---- animation ----
    _tick() {
        if (!this._timeline)
            return;
        const c = this._c;
        const t = nowMs();
        const dt = t - this._last;
        this._last = t;
        const px = v => v * this._scale;

        // close after the result
        if (this._result && this._phase === 'open') {
            const hold = this._result.kind === 'ok' ? c.success_hold_ms : c.fail_hold_ms;
            if (t - this._result.t >= hold) {
                this._phase = 'closing';
                this._tc = t;
            }
        }

        let pw, ph, reveal;
        if (this._phase === 'open') {
            const s = (t - this._t0) / MS_PER_S;
            const done = t - this._t0 >= c.open_ms;
            pw = done ? 1 : spring(s, c.spring_stiffness, c.spring_damping, c.spring_mass);
            ph = done ? 1 : spring(s, c.spring_stiffness * c.height_spring_ratio, c.spring_damping, c.spring_mass);
            reveal = clamp01((Math.min(pw, ph) - c.content_reveal_at) / (1 - c.content_reveal_at));
        } else {
            const q = clamp01((t - this._tc) / c.close_ms);
            if (q >= 1) {
                this._hide();
                return;
            }
            pw = ph = 1 - easeInBack(q, c.close_back);
            reveal = 1 - clamp01((t - this._tc) / c.content_fade_ms);
        }

        this._sc.step(dt);

        // drop geometry
        let breath = 0;
        if (this._result?.kind === 'ok') {
            const s = (t - this._result.t) / c.success_breath_ms;
            if (s < 1)
                breath = c.success_breath * Math.sin(Math.PI * s);
        }
        const w = px(lerp(c.seed_width_px, c.width_px, pw)) * (1 + breath);
        const h = px(lerp(c.seed_height_px, c.height_px, ph)) * (1 + breath * c.success_breath_height);
        const top = px(lerp(0, c.margin_top_px, ph));
        let shake = 0;
        if (this._result?.kind === 'fail') {
            const s = (t - this._result.t) / c.shake_ms;
            if (s < 1)
                shake = px(c.shake_px) * (1 - s) * Math.sin(TAU * c.shake_count * s);
        }
        const mon = this._monitor;
        this.set_position(Math.round(mon.x + (mon.width - w) / 2 + shake), Math.round(mon.y + top));
        this.set_size(w, h);
        const r = Math.max(0, h / 2);
        for (const a of [this._shadowLayer, this._haloLayer, this._tint, this._clip, this._fx])
            a.set_size(w, h);
        const am = px(c.aura_margin_px);
        this._aura.set_position(-am, -am);
        this._aura.set_size(w + 2 * am, h + 2 * am);
        this._geom = {w, h, am, reveal};
        this._aura.queue_repaint();
        if (this._result?.kind === 'ok' && t - this._result.t < c.sheen_ms + c.sheen_delay_ms)
            this._fx.queue_repaint();

        // glass: glowing border pulsing with the state color, halo below
        const state = this._sc.stateColor(t);
        const pulse = this._result ? 1 : (Math.sin(TAU * t / c.sweep_period_ms) + 1) / 2;
        const glow = [...state.slice(0, 3), c.border_glow_alpha * lerp(c.border_glow_min, 1, pulse)];
        const border = mixColor(this._colors.border, glow, reveal);
        const halo = this._result ? 1 - clamp01((t - this._result.t) / c.halo_fade_ms) * c.halo_result_decay : pulse;
        const shape = `background-color: ${c.background}; border-radius: ${r}px;`;
        const shadow = `box-shadow: 0 ${c.shadow_y_px}px ${c.shadow_blur_px}px ${c.shadow_spread_px}px`;
        this._setStyle(this._shadowLayer, `${shape} ${shadow} ${c.shadow_color};`);
        this._setStyle(this._haloLayer, `${shape} ${shadow} ${cssColor([...state.slice(0, 3), c.halo_alpha])};`);
        this._haloLayer.opacity = Math.round(OPACITY_FULL * reveal * lerp(c.border_glow_min, 1, halo));
        this._tint.set_style(`${shape} border: 1px solid ${cssColor(border)};`);

        this._content.set_position(Math.round((w - this._content.width) / 2),
            Math.round((h - this._content.height) / 2));
        this._content.opacity = Math.round(OPACITY_FULL * reveal);
        const cs = lerp(c.content_scale_from, 1, easeOutCubic(reveal));
        this._content.set_scale(cs, cs);

        const bounce = this._sc.bounce(t);
        this._scanner.set_scale(bounce, bounce);
        this._scanner.queue_repaint();
    }

    get _result() {
        return this._sc.result;
    }

    // change the style only if different (recomputing the blur is expensive)
    _setStyle(actor, style) {
        if (this._styleCache.get(actor) === style)
            return;
        this._styleCache.set(actor, style);
        actor.set_style(style);
    }

    // holographic aura around the pill + sparks on success
    _paintAura(area) {
        const c = this._c;
        const t = nowMs();
        const cr = area.get_context();
        const [W] = area.get_surface_size();
        const g = this._geom;
        if (!g) {
            cr.$dispose();
            return;
        }
        const k = W / (g.w + 2 * g.am);              // logical -> surface
        const w = g.w * k, h = g.h * k, cx = W / 2, cy = (g.h + 2 * g.am) * k / 2;
        const res = this._result;
        const q = res ? clamp01((t - res.t) / c.content_fade_ms) : 0;
        const state = res ? (res.kind === 'ok' ? this._colors.success : this._colors.fail) : null;
        const palette = c.aura_colors.map(x => {
            const col = x === 'accent' ? this._accent : parseColor(x);
            return state ? mixColor(col, state, q) : col;
        });
        let bloom = 1;
        if (res) {
            const s = clamp01((t - res.t) / c.aura_bloom_ms);
            bloom = 1 + c.aura_bloom * Math.sin(Math.PI * s);
        }
        const phase = (t % c.aura_period_ms) / c.aura_period_ms;
        const layers = c.aura_layers, n = c.aura_segments;
        const step = c.aura_layer_px * this._scale * k * bloom;
        // flat caps: no overlaps (and dots) between segments
        cr.setLineCap(Cairo.LineCap.BUTT);
        cr.setLineWidth(step * 2);
        for (let i = layers - 1; i >= 0; i--) {
            const off = (i + 0.5) * step;
            const alpha = c.aura_alpha * g.reveal * (1 - i / layers) ** 2;
            for (let j = 0; j < n; j++) {
                const col = paletteAt(palette, j / n + phase);
                const [x0, y0] = pillPoint(j / n, w, h, off);
                const [x1, y1] = pillPoint((j + 1) / n, w, h, off);
                cr.setSourceRGBA(col[0], col[1], col[2], alpha);
                cr.moveTo(cx + x0, cy + y0);
                cr.lineTo(cx + x1, cy + y1);
                cr.stroke();
            }
        }
        // sparks leaving from the edge
        if (res?.kind === 'ok') {
            const age = (t - res.t) / c.spark_ms;
            if (age < 1) {
                const flash = this._colors.flash, green = this._colors.success;
                for (const sp of this._sparks) {
                    const dist = c.spark_speed_px_s * this._scale * k * sp.speed * age * c.spark_ms / MS_PER_S;
                    const [x, y, nx, ny] = pillPoint(sp.u, w, h, 0);
                    const px0 = cx + x + nx * dist, py0 = cy + y + ny * dist;
                    const a = (1 - age) ** 2;
                    const col = mixColor(flash, green, age);
                    const rg = c.spark_glow_px * this._scale * k * sp.size;
                    const glow = new Cairo.RadialGradient(px0, py0, 0, px0, py0, rg);
                    glow.addColorStopRGBA(0, col[0], col[1], col[2], a);
                    glow.addColorStopRGBA(1, col[0], col[1], col[2], 0);
                    cr.setSource(glow);
                    cr.arc(px0, py0, rg, 0, TAU);
                    cr.fill();
                    cr.setSourceRGBA(1, 1, 1, a);
                    cr.arc(px0, py0, c.spark_px * this._scale * k * sp.size * (1 - age), 0, TAU);
                    cr.fill();
                }
            }
        }
        cr.$dispose();
    }

    // light sheen crossing the pill on success
    _paintFx(area) {
        const c = this._c;
        const cr = area.get_context();
        const [w, h] = area.get_surface_size();
        const res = this._result;
        const s = res ? (nowMs() - res.t - c.sheen_delay_ms) / c.sheen_ms : -1;
        if (res?.kind === 'ok' && s > 0 && s < 1) {
            const r = h / 2;
            cr.arc(r, r, r, Math.PI / 2, 3 * Math.PI / 2);
            cr.arc(w - r, r, r, -Math.PI / 2, Math.PI / 2);
            cr.closePath();
            cr.clip();
            const band = w * c.sheen_width;
            const x = lerp(-band, w + band, easeOutCubic(s));
            const skew = h * c.sheen_skew;
            const g = new Cairo.LinearGradient(x - band / 2, 0, x + band / 2 + skew, h);
            g.addColorStopRGBA(0, 1, 1, 1, 0);
            g.addColorStopRGBA(0.5, 1, 1, 1, c.sheen_alpha * Math.sin(Math.PI * s));
            g.addColorStopRGBA(1, 1, 1, 1, 0);
            cr.setSource(g);
            cr.paint();
        }
        cr.$dispose();
    }

    _hide() {
        this._timeline?.stop();
        this._phase = 'hidden';
        this.visible = false;
    }

    screenshot(path) {
        const [x, y] = this.get_transformed_position();
        const [w, h] = this.get_transformed_size();
        const m = this._c.screenshot_margin_px * this._scale;
        const file = Gio.File.new_for_path(path);
        const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
        const shot = new Shell.Screenshot();
        shot.screenshot_area(Math.max(0, x - m), Math.max(0, y), w + 2 * m, h + m * 2, stream,
            (o, res) => {
                try {
                    o.screenshot_area_finish(res);
                } catch (e) {
                    logError(e, 'irface screenshot');
                }
                stream.close(null);
            });
    }
});

// Face state on the lock screen, shared by the badges (clock and
// password): keeps the events of the last scan for badges created later.
class LockFace {
    constructor() {
        this._badges = new Set();
        this._log = [];
    }

    handle(msg) {
        if (msg.event === 'start' || msg.event === 'skip')
            this._log = [];
        // for frames, only the last one is needed
        if (msg.event === 'frame')
            this._log = this._log.filter(m => m.event !== 'frame');
        this._log.push(msg);
        for (const b of this._badges)
            b.handle(msg, false);
    }

    attach(badge) {
        this._badges.add(badge);
        for (const m of this._log)
            badge.handle(m, true);
    }

    detach(badge) {
        this._badges.delete(badge);
    }
}

// "Glass" badge with scanner and two lines of text: below the lock screen
// clock and above the password field. It animates only during the scan
// and the result; when idle it does not redraw (battery).
const LockBadge = GObject.registerClass(
class IrfaceLockBadge extends St.BoxLayout {
    _init(popupCfg, lockCfg, model, onRetry) {
        const b = lockCfg.badge;
        super._init({
            x_align: Clutter.ActorAlign.CENTER,
            style: `background-color: ${b.background}; border-radius: ${b.radius_px}px;` +
                `border: 1px solid ${b.border}; padding: ${b.padding_v_px}px ${b.padding_h_px}px;` +
                `spacing: ${b.gap_px}px; min-width: ${b.min_width_px}px; margin-top: ${b.margin_top_px}px;`,
        });
        this._pc = popupCfg;
        this._lc = lockCfg;
        this._b = b;
        this._model = model;
        this._scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        this._colors = scannerColors(popupCfg);
        this._sc = new Scanner(popupCfg, this._colors, this._scale, b.scanner_px);
        this._sc.reset(this._accent());

        const px = v => v * this._scale;
        this._scanner = new St.DrawingArea({
            width: px(b.scanner_px), height: px(b.scanner_px), y_align: Clutter.ActorAlign.CENTER,
        });
        this._scanner.set_pivot_point(0.5, 0.5);
        this._scanner.connect('repaint', area => this._sc.paint(area));
        const texts = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL, y_align: Clutter.ActorAlign.CENTER, x_expand: true,
        });
        this._title = new St.Label({
            style: `font-size: ${b.font_title_pt}pt; font-weight: bold; color: ${popupCfg.text_color};`,
        });
        this._sub = new St.Label({style: `font-size: ${b.font_sub_pt}pt; color: ${popupCfg.subtext_color};`});
        texts.add_child(this._title);
        texts.add_child(this._sub);
        this.add_child(this._scanner);
        this.add_child(texts);
        // after a failure: repeat the scan. It does not take keyboard focus, so
        // the password can always be typed without clicking elsewhere
        const btnStyle = bg => `background-color: ${bg}; border-radius: ${b.button_radius_px}px;` +
            `padding: ${b.button_padding_v_px}px ${b.button_padding_h_px}px;` +
            `font-size: ${b.font_button_pt}pt; font-weight: bold; color: ${popupCfg.text_color};`;
        this._button = new St.Button({
            label: lockCfg.texts.retry_button,
            can_focus: false,
            reactive: true,
            track_hover: true,
            y_align: Clutter.ActorAlign.CENTER,
            visible: false,
            style: btnStyle(b.button_background),
        });
        this._button.connect('notify::hover', btn =>
            btn.set_style(btnStyle(btn.hover ? b.button_background_hover : b.button_background)));
        this._button.connect('clicked', () => onRetry?.());
        this.add_child(this._button);

        this._timeline = new Clutter.Timeline({actor: this, duration: MS_PER_S, repeat_count: -1});
        this._timeline.connect('new-frame', () => this._tick());
        this._state = 'idle';
        this._showIdle(lockCfg.texts.idle_sub);
        this.connect('destroy', () => {
            model.detach(this);
            this._timeline.stop();
            this._timeline.run_dispose();
            this._timeline = null;
        });
    }

    // call after insertion into the stage (replays the last scan)
    attach() {
        this._model.attach(this);
    }

    _accent() {
        const c = this._pc.scan_color;
        return c === 'accent' ? accentColor() : parseColor(c);
    }

    _showIdle(sub) {
        this._state = 'idle';
        this._updateHidden?.(false);
        this._button.visible = false;
        this._sc.reset(this._accent(), true);
        this._setText(this._lc.texts.idle, sub, false);
        this._timeline?.stop();
        this._scanner.set_scale(1, 1);
        this._scanner.queue_repaint();
        this._tintBorder(null);
    }

    // with the top popup active, the badge hides during the scan (a single
    // animation) and comes back for the waiting state and the Retry button
    _updateHidden(replay) {
        const hide = this._lc.show_popup && this._b.hide_while_scanning && this._state === 'scan';
        const opacity = hide ? 0 : OPACITY_FULL;
        if (this.opacity === opacity)
            return;
        this.remove_transition('opacity');
        if (replay || !this.mapped)
            this.opacity = opacity;
        else
            this.ease({opacity, duration: this._pc.content_fade_ms, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
    }

    handle(msg, replay) {
        this._handle(msg, replay);
        this._updateHidden(replay);
    }

    _handle(msg, replay) {
        const ev = msg.event, T = this._lc.texts, titles = this._pc.titles;
        if (ev === 'start') {
            this._button.visible = false;
            this._state = 'scan';
            this._sc.reset(this._accent());
            this._setText(titles.start, T.scan_sub, !replay);
            this._animate();
        } else if (ev === 'skip') {
            const text = T.skip[msg.reason];
            if (text) {
                this._state = 'skip';
                this._sc.reset(this._accent());
                this._sc.setResult('fail');
                this._setText(text, T.skip_sub, !replay);
                this._button.visible = true;
                this._animate();
            }
        } else if (ev === 'cancel') {
            if (this._state === 'scan')
                this._showIdle(T.idle_sub);
        } else if (this._state !== 'scan') {
            // result or frame of a scan that is already closed: ignore
        } else if (ev === 'face') {
            this._setText(titles.face, null, !replay);
        } else if (ev === 'frame') {
            this._sc.setFrame(msg.face, msg.progress);
        } else if (ev === 'ok') {
            this._state = 'ok';
            this._sc.setResult('ok');
            this._setText(titles.ok.replace('{name}', firstName()), T.ok_sub, !replay);
            this._animate();
        } else if (ev.startsWith('fail')) {
            this._state = 'fail';
            this._sc.setResult('fail');
            this._setText(titles[ev] ?? titles['fail:nomatch'], this._pc.subtitles.fail, !replay);
            this._button.visible = true;
            this._animate();
        }
    }

    _setText(title, sub, animate) {
        const fade = this._pc.content_fade_ms / 2;
        for (const [label, text] of [[this._title, title], [this._sub, sub]]) {
            if (text === null || label.text === text)
                continue;
            label.remove_all_transitions();
            if (!animate || !this.mapped) {
                label.text = text;
                label.opacity = OPACITY_FULL;
                continue;
            }
            label.ease({
                opacity: 0,
                duration: fade,
                mode: Clutter.AnimationMode.EASE_IN_QUAD,
                onComplete: () => {
                    label.text = text;
                    label.ease({opacity: OPACITY_FULL, duration: fade, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
                },
            });
        }
    }

    _animate() {
        this._last = nowMs();
        if (this._timeline && this.get_stage() && !this._timeline.is_playing())
            this._timeline.start();
        this._tick();
    }

    _tintBorder(color) {
        const style = color
            ? `border-color: ${cssColor([...color.slice(0, 3), this._b.border_glow_alpha])};`
            : `border-color: ${this._b.border};`;
        if (style !== this._borderStyle) {
            this._borderStyle = style;
            this.set_style(`${this.get_style().replace(/border-color:[^;]*;/g, '')}${style}`);
        }
    }

    _tick() {
        if (!this._timeline)
            return;
        const t = nowMs();
        this._sc.step(t - this._last);
        this._last = t;
        const bounce = this._sc.bounce(t);
        this._scanner.set_scale(bounce, bounce);
        this._scanner.queue_repaint();
        // border: quantized state color (few style recalculations)
        const col = this._sc.stateColor(t);
        const q = this._b.border_color_steps;
        this._tintBorder(col.map(v => Math.round(v * q) / q));
        if (this._sc.settled(t))
            this._timeline.stop();
    }
});

// "watch" channel with the daemon: scan events of your own user.
class Watcher {
    constructor(path, reconnectMs, onMessage) {
        this._path = path;
        this._reconnectMs = reconnectMs;
        this._onMessage = onMessage;
        this._cancellable = new Gio.Cancellable();
        this._retryId = 0;
    }

    start() {
        const client = new Gio.SocketClient();
        client.connect_async(Gio.UnixSocketAddress.new(this._path), this._cancellable, (c, res) => {
            try {
                this._conn = c.connect_finish(res);
                this._conn.get_output_stream().write_all(
                    new TextEncoder().encode(`${JSON.stringify({cmd: 'watch'})}\n`), null);
                this._in = new Gio.DataInputStream({base_stream: this._conn.get_input_stream()});
                this._read();
            } catch (e) {
                this._retry();
            }
        });
    }

    _read() {
        this._in.read_line_async(GLib.PRIORITY_DEFAULT, this._cancellable, (s, res) => {
            let line;
            try {
                [line] = s.read_line_finish_utf8(res);
            } catch (e) {
                this._retry();
                return;
            }
            if (line === null) {
                this._retry();
                return;
            }
            if (this._cancellable.is_cancelled())
                return;
            try {
                this._onMessage(JSON.parse(line));
            } catch (e) {
                logError(e, 'irface event');
            }
            this._read();
        });
    }

    _retry() {
        if (this._cancellable.is_cancelled())
            return;
        this._conn?.close(null);
        this._conn = null;
        this._retryId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, this._reconnectMs, () => {
            this._retryId = 0;
            this.start();
            return GLib.SOURCE_REMOVE;
        });
    }

    stop() {
        this._cancellable.cancel();
        if (this._retryId)
            GLib.source_remove(this._retryId);
        this._conn?.close(null);
    }
}

export default class IrfaceExtension extends Extension {
    enable() {
        this._enabled = true;
        this._patches = [];
        loadConfig().then(cfg => {
            if (this._enabled)
                this._start(cfg);
        }).catch(e => logError(e, 'irface: cannot read config'));
    }

    _start(cfg) {
        const ui = cfg.ui;
        this._cfg = cfg;
        this._popup = new Popup(ui.popup);
        this._lockFace = new LockFace();
        // automatic scan allowed: one per wake-up; after a failure, retry only
        // with the badge button
        this._armed = true;
        this._route = msg => {
            if (!msg.event || !this._enabled)
                return;
            const lock = msg.service === ui.lock_service;
            if (lock) {
                if (msg.event === 'start' || msg.event === 'skip')
                    this._armed = false;
                else if (msg.event === 'cancel')   // stopped by GNOME: it can start again
                    this._armed = true;
                this._lockFace.handle(msg);
            }
            // on the lock screen the badge is already there: no popup
            if (!(lock && !ui.lock.show_popup && Main.screenShield?.locked))
                this._popup.handle(msg);
        };
        this._watcher = new Watcher(cfg.paths.socket, ui.popup.reconnect_ms, msg => this._route(msg));
        this._watcher.start();
        this._patchVerifier(ui.lock_service);
        this._patchUnlockDialog(ui);
        if (ui.unlock.stagger_extensions)
            this._patchExtensionEnable(ui.unlock);
        if (ui.popup.debug_dbus) {
            this._dbus = Gio.DBusExportedObject.wrapJSObject(DEBUG_IFACE, {
                Event: json => this._route(JSON.parse(json)),
                Screenshot: path => this._popup.screenshot(path),
                ScreenshotFull: path => {
                    const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
                    new Shell.Screenshot().screenshot(false, stream, (o, res) => {
                        try {
                            o.screenshot_finish(res);
                        } catch (e) {
                            logError(e, 'irface screenshot');
                        }
                        stream.close(null);
                    });
                },
                Lock: () => {
                    Main.screenShield.lock(false);
                    Main.screenShield._setLocked(true);
                    Main.screenShield._wakeUpScreen();
                },
                ShowPrompt: () => Main.screenShield._dialog?._showPrompt(),
                Unlock: () => Main.screenShield.deactivate(true),
                Type: text => {
                    const p = Main.screenShield._dialog?._authPrompt;
                    for (const ch of text)
                        p?.addCharacter(ch);
                },
                // real keys (virtual device): "space,h,e,l,l,o,Return@150"
                Keys: spec => {
                    const [list, gapStr] = spec.split('@');
                    const gap = Number(gapStr);
                    const seat = global.stage.context.get_backend().get_default_seat();
                    this._vkbd ??= seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
                    const names = list.split(',');
                    let i = 0;
                    const press = () => {
                        if (i >= names.length)
                            return GLib.SOURCE_REMOVE;
                        const keyval = Clutter[`KEY_${names[i++]}`];
                        const us = GLib.get_monotonic_time();
                        this._vkbd.notify_keyval(us, keyval, Clutter.KeyState.PRESSED);
                        this._vkbd.notify_keyval(us + 1, keyval, Clutter.KeyState.RELEASED);
                        this._debugLog?.push(`${Math.round(nowMs()) % 100000} key ${names[i - 1].length > 1 ? names[i - 1] : '*'}`);
                        return GLib.SOURCE_CONTINUE;
                    };
                    press();
                    GLib.timeout_add(GLib.PRIORITY_DEFAULT, gap, press);
                },
                NoFace: off => (this._debugNoFace = off),
                Retry: () => this._retryNow?.(),
                Probe: () => {
                    const p = Main.screenShield._dialog?._authPrompt;
                    return JSON.stringify({
                        locked: Main.screenShield.locked,
                        len: p?._entry.get_text().length, reactive: p?._entry.reactive,
                        focus: global.stage.key_focus?.constructor.name,
                        status: p?.verificationStatus,
                        page: Main.screenShield._dialog?._activePage === Main.screenShield._dialog?._promptBox ? 'prompt' : 'clock',
                    });
                },
            });
            this._dbus.export(Gio.DBus.session, '/io/github/cicciovillari/FaceUnlock/Popup');
        }
    }

    _patch(proto, name, fn) {
        const orig = proto[name];
        proto[name] = function (...args) {
            return fn.call(this, orig, ...args);
        };
        this._patches.push([proto, name, orig]);
    }

    // The face PAM service runs in the background next to the password; if
    // it fails it does not interrupt anything (the password stays available).
    _patchVerifier(svc) {
        const V = GdmUtil.ShellUserVerifier.prototype;
        const ext = this;
        // never let the password flow fail: every error stays here.
        // The face scan starts only on request (ext._wantScan: mouse, resume,
        // Retry button), never by itself at every GNOME verification start
        const start = v => {
            try {
                if (!ext._wantScan || ext._debugNoFace || !v._userVerifier || !v._userName || v._activeServices.has(svc) ||
                    v._unavailableServices.has(svc) || !v._serviceIsAvailable(svc))
                    return;
                // like GNOME does for the fingerprint: after a finished verification
                // the "hold" is released and cannot be acquired again
                if (ext._cfg.ui.lock.replace_hold && !v._hold?.isAcquired())
                    v._hold = new Batch.Hold();
                ext._wantScan = false;
                v._startService(svc).catch(e => logError(e, 'irface'));
            } catch (e) {
                logError(e, 'irface');
            }
        };
        V.irfaceRetry = function () {
            start(this);
        };
        V.irfaceActive = function () {
            return this._activeServices?.has(svc) ?? false;
        };
        this._patches.push([V, 'irfaceRetry', undefined], [V, 'irfaceActive', undefined]);
        this._patch(V, '_startBackgroundServices', function (orig, ...a) {
            orig.apply(this, a);
            start(this);
        });
        if (this._cfg.ui.lock.trace)
            this._installTrace(V);
        this._patch(V, '_onConversationStopped', function (orig, client, serviceName) {
            if (serviceName === svc) {
                this._activeServices.delete(svc);
                return;
            }
            orig.call(this, client, serviceName);
        });
        this._patch(V, '_onServiceUnavailable', function (orig, client, serviceName, msg) {
            if (serviceName === svc) {
                this._unavailableServices.add(svc);
                return;
            }
            orig.call(this, client, serviceName, msg);
        });
        for (const name of ['_onInfo', '_onProblem', '_onInfoQuery', '_onSecretInfoQuery']) {
            this._patch(V, name, function (orig, client, serviceName, ...rest) {
                if (serviceName === svc)
                    return;
                orig.call(this, client, serviceName, ...rest);
            });
        }
    }

    // Diagnostics (ui.lock.trace): logs to the journal the calls of the GDM
    // verifier, of the prompt and of the lock screen, with service names, the
    // text length in the field and keyboard focus. NEVER the text or answers.
    _installTrace(V) {
        const t0 = nowMs();
        const say = msg => console.log(`irface-trace ${((nowMs() - t0) / MS_PER_S).toFixed(3)} ${msg}`);
        const svcArgs = a => a.filter(x => typeof x === 'string' && x.startsWith('gdm')).join(',');
        const wrap = (proto, cls, names, extra) => {
            for (const name of names) {
                if (typeof proto[name] !== 'function')
                    continue;
                this._patch(proto, name, function (orig, ...a) {
                    let info = '';
                    try {
                        info = extra(this, name, a);
                    } catch (e) {}
                    say(`${cls}.${name}(${svcArgs(a)})${info}`);
                    return orig.apply(this, a);
                });
            }
        };
        wrap(V, 'V', ['begin', 'cancel', '_onReset', '_verificationFailed', '_onConversationStarted',
            '_onConversationStopped', '_onSecretInfoQuery', '_onInfoQuery', '_onProblem', '_onInfo',
            '_onServiceUnavailable', '_startService', '_retry', 'answerQuery', '_onVerificationComplete',
            '_startBackgroundServices'], (v, name, a) =>
            ` active=[${[...(v._activeServices ?? [])]}]` +
            (name === 'answerQuery' ? ` answerLen=${String(a[1] ?? '').length}` : ''));
        wrap(AuthPrompt.AuthPrompt.prototype, 'P', ['begin', 'reset', 'clear', 'cancel', '_onAskQuestion',
            'updateSensitivity', '_activateNext', '_onVerificationFailed', '_onReset', 'addCharacter',
            'vfunc_hide'], (p, name, a) =>
            ` len=${p._entry?.get_text().length} react=${p._entry?.reactive} status=${p.verificationStatus}` +
            (name === 'updateSensitivity' ? ` arg=${a[0]}` : ''));
        wrap(UnlockDialog.UnlockDialog.prototype, 'U', ['_showPrompt', '_showClock', '_ensureAuthPrompt',
            '_fail', '_maybeDestroyAuthPrompt', '_onReset'], () => '');
        global.stage.connectObject('notify::key-focus', () => {
            const f = global.stage.key_focus;
            say(`focus -> ${f ? f.constructor.name : 'null'}${f?.get_text ? ` len=${f.get_text().length}` : ''}`);
        }, this);
        this._traceCleanup = () => global.stage.disconnectObject(this);
    }

    // Lock screen, simple logic:
    // - the face works only while the clock is shown; it starts on the first
    //   mouse/touchpad movement, on resume from suspend, or with the Retry
    //   button (after a failure). Never from a key press.
    // - on the first key press (space, enter, character) or click the password
    //   prompt opens exactly as in GNOME: the face scan is stopped (GNOME
    //   itself resets the verification) and from then on only the password works.
    _patchUnlockDialog(ui) {
        const ext = this;
        const U = UnlockDialog.UnlockDialog.prototype;
        const onClock = dialog => dialog._activePage !== dialog._promptBox;
        const trigger = (dialog, force) => {
            try {
                if (!dialog || dialog._irfaceDestroyed || !onClock(dialog))
                    return;
                if (force)
                    ext._armed = true;
                if (!ext._armed || (!force && nowMs() - dialog._irfaceLockedAt < ui.popup.lock_grace_ms))
                    return;
                ext._wantScan = true;
                const v = dialog._authPrompt?._userVerifier;
                if (v?._userVerifier)
                    v.irfaceRetry();
                else if (!dialog._authPrompt)
                    dialog._ensureAuthPrompt();   // the verification starts the face scan
            } catch (e) {
                logError(e, 'irface');
            }
        };
        this._retryNow = () => {
            ext._retryClickAt = nowMs();
            trigger(Main.screenShield?._dialog, true);
        };
        const armDialog = dialog => {
            if (dialog._irfaceArmed)
                return;
            dialog._irfaceArmed = true;
            dialog._irfaceLockedAt = nowMs();
            ext._armed = true;
            ext._wantScan = false;
            // mouse / touchpad: movement only, keys are for the password
            dialog.connect('captured-event', (actor, event) => {
                if (event.type() === Clutter.EventType.MOTION && ext._armed)
                    trigger(dialog, false);
                return Clutter.EVENT_PROPAGATE;
            });
            // screen turned off or on again: new wake-up
            global.backend.get_monitor_manager().connectObject('power-save-mode-changed',
                () => (ext._armed = true), dialog);
            // resume from suspend
            LoginManager.getLoginManager().connectObject('prepare-for-sleep', (lm, aboutToSuspend) => {
                if (aboutToSuspend)
                    return;
                ext._armed = true;
                trigger(dialog, false);
            }, dialog);
            // The prompt prepared behind the clock (for the face) takes keyboard
            // focus: keys would go into the invisible password field and the
            // prompt would not open. While the clock is shown, focus stays on the
            // lock screen, so the first key press opens the password prompt as in
            // GNOME.
            global.stage.connectObject('notify::key-focus', () => {
                const f = global.stage.key_focus;
                if (f && f !== dialog && onClock(dialog) && dialog._promptBox?.contains(f))
                    dialog.grab_key_focus();
            }, dialog);
            dialog.connect('destroy', () => (dialog._irfaceDestroyed = true));
        };
        // after the password prompt opens, the cursor goes into the field (with
        // the prompt already prepared, GNOME does not move it by itself)
        const focusEntry = dialog => {
            try {
                const entry = dialog._authPrompt?._entry;
                if (entry?.reactive && !entry.has_key_focus())
                    entry.grab_key_focus();
            } catch (e) {
                logError(e, 'irface');
            }
        };
        // first key press or click: password as in GNOME, the face scan stops
        this._patch(U, '_showPrompt', function (orig, ...a) {
            try {
                // a click on the Retry button must not open the password prompt
                if (nowMs() - (ext._retryClickAt ?? 0) < ui.lock.retry_click_guard_ms)
                    return undefined;
                if (ui.lock.face_while_typing) {
                    // face in parallel with the password: it also starts on the first
                    // key press if it has not started yet in this wake-up
                    ext._wantScan = ext._armed;
                    const r = orig.apply(this, a);
                    focusEntry(this);
                    const v = this._authPrompt?._userVerifier;
                    if (ext._wantScan && v?._userVerifier)
                        GLib.timeout_add(GLib.PRIORITY_DEFAULT, ui.lock.face_start_delay_ms, () => {
                            v.irfaceRetry();
                            return GLib.SOURCE_REMOVE;
                        });
                    return r;
                }
                ext._wantScan = false;
                if (this._activePage !== this._promptBox &&
                    this._authPrompt?._userVerifier?.irfaceActive?.())
                    this._authPrompt.reset();   // cancel the face scan, restart with the password only
            } catch (e) {
                logError(e, 'irface');
            }
            const r = orig.apply(this, a);
            focusEntry(this);
            return r;
        });
        // badge below the clock (date) and above the password field (avatar)
        const addBadge = (parent, after) => {
            if (!parent || !after || parent._irfaceBadge)
                return;
            const badge = new LockBadge(ui.popup, ui.lock, ext._lockFace, () => ext._retryNow?.());
            parent.insert_child_above(badge, after);
            parent._irfaceBadge = badge;
            badge.attach();
            badge.connect('destroy', () => (parent._irfaceBadge = null));
        };
        this._patch(U, 'open', function (orig, ...a) {
            const r = orig.apply(this, a);
            try {
                armDialog(this);
                if (ui.lock.badge.on_clock)
                    addBadge(this._clock, this._clock?._date);
            } catch (e) {
                logError(e, 'irface');
            }
            return r;
        });
        this._patch(U, '_ensureAuthPrompt', function (orig, ...a) {
            const r = orig.apply(this, a);
            try {
                if (ui.lock.badge.on_prompt)
                    addBadge(this._authPrompt, this._authPrompt?._userWell);
            } catch (e) {
                logError(e, 'irface');
            }
            return r;
        });
    }

    // On unlock, GNOME enables all extensions at once while the lock screen
    // slides away: the shell freezes for ~1.5 s. Here we wait until the lock
    // screen is gone and enable one extension per frame. On error we fall
    // back to the GNOME behavior.
    _patchExtensionEnable(cfg) {
        const mgr = Main.extensionManager;
        const orig = mgr._enableAllExtensions;
        if (typeof orig !== 'function')
            return;
        const unlocking = () => Main.screenShield?.active &&
            Main.sessionMode.currentMode !== 'unlock-dialog' && !Main.sessionMode.isGreeter;
        const shieldDown = () => new Promise(resolve => {
            const shield = Main.screenShield;
            if (!shield.active) {
                resolve();
                return;
            }
            let sig = 0, timer = 0;
            const done = () => {
                if (sig)
                    shield.disconnect(sig);
                if (timer)
                    GLib.source_remove(timer);
                sig = timer = 0;
                resolve();
            };
            sig = shield.connect('active-changed', () => {
                if (!shield.active)
                    done();
            });
            timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, cfg.max_wait_ms, () => {
                timer = 0;
                done();
                return GLib.SOURCE_REMOVE;
            });
        });
        // let at least one frame be drawn between two extensions
        const nextFrame = () => new Promise(resolve => {
            GLib.timeout_add(GLib.PRIORITY_LOW, cfg.gap_ms, () => {
                resolve();
                return GLib.SOURCE_REMOVE;
            });
        });
        mgr._enableAllExtensions = async function () {
            if (!unlocking() || !this._initializationPromise)
                return orig.call(this);
            try {
                await this._initializationPromise;
                await shieldDown();
                for (const uuid of this._enabledExtensions.slice()) {
                    const ext = this.lookup(uuid);
                    if (!ext || ext.state === ExtensionState.ACTIVE)
                        continue;
                    // eslint-disable-next-line no-await-in-loop
                    await nextFrame();
                    // eslint-disable-next-line no-await-in-loop
                    await this._callExtensionEnable(uuid);
                }
            } catch (e) {
                logError(e, 'irface: staggered extension enable');
            }
            // safety net: whatever is missing is enabled by GNOME as usual
            return orig.call(this);
        };
        this._restoreEnable = () => {
            if (mgr._enableAllExtensions !== orig)
                delete mgr._enableAllExtensions;
        };
    }

    disable() {
        this._enabled = false;
        this._traceCleanup?.();
        this._traceCleanup = null;
        this._restoreEnable?.();
        this._restoreEnable = null;
        for (const [proto, name, orig] of (this._patches ?? []).reverse()) {
            if (orig === undefined)
                delete proto[name];
            else
                proto[name] = orig;
        }
        this._patches = [];
        this._dbus?.unexport();
        this._dbus = null;
        this._watcher?.stop();
        this._watcher = null;
        this._popup?.destroy();
        this._popup = null;
    }
}
