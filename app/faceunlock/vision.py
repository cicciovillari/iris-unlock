"""Heavy work in a thread: models, IR camera, inference.

The thread never touches GTK: it hands results over with a `post` function
that moves them to the main loop (GLib.idle_add).
"""
import errno
import math
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from irface.camera import Camera, find_device, privacy_closed
from irface.engine import Engine, face_stats, match

from .settings import BYTE_MAX, MS_PER_S

# indices of the 5 SCRFD keypoints
LEFT_EYE, RIGHT_EYE, NOSE, LEFT_MOUTH, RIGHT_MOUTH = range(5)


@dataclass
class FaceInfo:
    box: np.ndarray       # x1, y1, x2, y2 (display coordinates)
    kps: np.ndarray       # 5 x 2 (display coordinates)
    size: float


@dataclass
class FrameInfo:
    img: np.ndarray                   # image to show (already mirrored)
    face: FaceInfo | None = None
    hint: str = ""                    # text to show (empty = none)
    # enrollment
    progress: list = field(default_factory=list)   # per pose group: 0..1
    pose: tuple | None = None         # calibrated pose vector (yaw, pitch)
    pose_bin: int | None = None
    accepted: int | None = None       # group that just received a sample
    samples: int = 0
    # test
    score: float | None = None
    recognized: bool = False
    quality_ok: bool = False          # valid face regardless of the threshold
    latency_ms: float | None = None


def diverse(embs, n, dedupe, seed=None):
    """Pick up to n samples that are as different from each other as possible
    (like the CLI). With seed (samples already saved) those are avoided: only
    new samples are picked."""
    if not len(embs):
        return embs
    ref = np.zeros((0, embs.shape[1]), embs.dtype) if seed is None else seed
    chosen = [] if len(ref) else [0]
    while len(chosen) < min(n, len(embs)):
        pool = np.vstack([ref, embs[chosen]]) if chosen else ref
        sims = (embs @ pool.T).max(axis=1)
        sims[chosen] = np.inf
        i = int(np.argmin(sims))
        if sims[i] >= dedupe:
            break
        chosen.append(i)
    return embs[chosen]


def head_pose(kps):
    """Raw pose from the 5 landmarks (display coordinates): yaw = nose offset
    along the eye axis / distance between the eyes (positive towards the right
    of the screen); ratio = nose position between eyes and mouth."""
    eyes = (kps[LEFT_EYE] + kps[RIGHT_EYE]) / 2
    mouth = (kps[LEFT_MOUTH] + kps[RIGHT_MOUTH]) / 2
    axis = kps[RIGHT_EYE] - kps[LEFT_EYE]
    iod = float(np.linalg.norm(axis))
    if iod <= 0:
        return None
    u = axis / iod
    if u[0] < 0:
        u = -u
    n = np.array([-u[1], u[0]])          # perpendicular, pointing down
    down = float((mouth - eyes) @ n)
    if down <= 0:
        return None
    rel = kps[NOSE] - eyes
    return float(rel @ u) / iod, float(rel @ n) / down


class Job:
    """Base: one camera session (enrollment or test)."""
    frames_per_open = 0       # 0 = camera kept open
    finished = False

    def process(self, vision, img, face_raw, info):
        raise NotImplementedError


class Enrollment(Job):
    def __init__(self, cfg):
        self.cfg = cfg
        self.e = cfg["enroll"]
        self.a = cfg["app"]["enroll"]
        self.lv = cfg["liveness"]
        self.frames_per_open = self.e["frames_per_open"]
        self.bins = self.a["bins"]
        self.angles = [math.atan2(b["pitch"], b["yaw"]) for b in self.bins]
        self.counts = [0] * len(self.bins)
        self.embs = []
        self.neutral = (0.0, self.a["pitch_neutral"])
        self.calib = []
        self.calibrated = False
        self.last_accept = 0.0
        self.elapsed = 0.0
        self.last_t = None
        self.result = None        # "done" | "timeout"

    def progress(self):
        return [min(c / b["target"], 1.0) for c, b in zip(self.counts, self.bins)]

    def target(self):
        for i, (c, b) in enumerate(zip(self.counts, self.bins)):
            if c < b["target"]:
                return i
        return None

    def pose_vec(self, raw):
        yaw0, ratio0 = self.neutral
        return raw[0] - yaw0, (raw[1] - ratio0) * self.a["pitch_gain"]

    def classify(self, vec):
        r = math.hypot(*vec)
        if r <= self.a["center_radius"]:
            return 0, None
        if r > self.a["max_radius"]:
            return None, "too_far"
        if r < self.a["direction_min_radius"]:
            return None, None
        ang = math.atan2(vec[1], vec[0])
        best, bd = None, math.inf
        for i, a in enumerate(self.angles):
            if i == 0:
                continue
            d = abs(math.remainder(ang - a, math.tau))
            if d < bd:
                best, bd = i, d
        return best, None

    def gate(self, img, f):
        """Reason why the frame is not usable, or None."""
        e, a, lv = self.e, self.a, self.lv
        h, w = img.shape[:2]
        if f.size < e["min_face_px"]:
            return "small"
        if f.size > a["max_face_ratio"] * h:
            return "large"
        x1, y1, x2, y2 = f.box
        m = e["edge_margin_px"]
        if x1 < m or y1 < m or x2 > w - m or y2 > h - m:
            return "cut"
        b, c = face_stats(img, f)
        if b < lv["min_face_brightness"] or c < lv["min_face_contrast"]:
            return "dark"
        if f.score < e["min_det_score"]:
            return "unsteady"
        return None

    def process(self, vision, img, f, info):
        now = time.monotonic()
        if self.last_t is not None:
            self.elapsed += min(now - self.last_t, self.cfg["camera"]["read_timeout_s"])
        self.last_t = now
        texts = self.a["texts"]
        tgt = self.target()
        info.hint = self.bins[tgt]["hint"] if tgt is not None else texts["done"]
        if f is None:
            info.hint = texts["noface"]
        else:
            why = self.gate(img, f)
            raw = head_pose(info.face.kps)
            if why is None and raw is not None:
                if not self.calibrated:
                    self.calib.append(raw)
                    if len(self.calib) >= self.a["calibrate_frames"]:
                        med = tuple(np.median(np.array(self.calib), axis=0))
                        self.neutral, saved = med, self.neutral
                        if math.hypot(*self.pose_vec(saved)) > self.a["calibrate_max_offset"]:
                            self.neutral = saved
                        self.calibrated = True
                else:
                    vec = self.pose_vec(raw)
                    info.pose = vec
                    b, why = self.classify(vec)
                    info.pose_bin = b
                    if (b is not None and self.counts[b] < self.bins[b]["target"]
                            and now - self.last_accept >= self.a["sample_interval_s"]):
                        self.embs.append(vision.engine.rec.embed(img, f))
                        self.counts[b] += 1
                        self.last_accept = now
                        info.accepted = b
            if why is not None:
                info.hint = texts[why]
        info.progress = self.progress()
        info.samples = len(self.embs)
        if self.target() is None:
            self.result, self.finished = "done", True
        elif self.elapsed > self.a["timeout_s"]:
            self.finished = True
            self.result = "done" if len(self.embs) >= self.a["min_samples"] else "timeout"
            info.hint = texts["timeout"]

    def selection(self, saved=None):
        """Samples to send to the service."""
        embs = np.array(self.embs, np.float32)
        e = self.e
        if saved is None or not len(saved):
            return diverse(embs, e["samples"], e["dedupe_similarity"])
        room = max(e["max_samples"] - len(saved), self.a["append_min_new"])
        return diverse(embs, room, e["dedupe_similarity"], seed=np.asarray(saved, np.float32))


class Recognition(Job):
    def __init__(self, cfg, embeddings):
        self.cfg = cfg
        self.embs = np.asarray(embeddings, np.float32)

    def process(self, vision, img, f, info):
        a, lv = self.cfg["auth"], self.cfg["liveness"]
        if f is None:
            return
        t = time.monotonic()
        s = match(self.embs, vision.engine.rec.embed(img, f), a["top_k"])
        b, c = face_stats(img, f)
        info.score = s
        info.quality_ok = (f.size >= a["min_face_px"] and f.score >= a["min_det_score"]
                           and b >= lv["min_face_brightness"] and c >= lv["min_face_contrast"])
        info.recognized = info.quality_ok and s >= a["match_threshold"]
        info.latency_ms = (info.latency_ms or 0.0) + (time.monotonic() - t) * MS_PER_S


class Vision(threading.Thread):
    """Single thread: loads the models and drives the camera for the current
    job. The camera is open only if there is a job AND the app is active."""

    def __init__(self, cfg, post):
        super().__init__(daemon=True, name="irface-vision")
        self.cfg = cfg
        self.post = post            # post(kind, data): called from the thread
        self.cond = threading.Condition()
        self.job = None
        self.active = False
        self.quit = False
        self.gen = 0
        self.engine = None
        self.dev = None
        self.last_status = None
        p = cfg["app"]["preview"]
        self.mirror = p["mirror"]
        self.lut = (np.power(np.arange(int(BYTE_MAX) + 1) / BYTE_MAX, p["gamma"])
                    * BYTE_MAX).round().astype(np.uint8)

    # --- commands from the main thread ---
    def set_job(self, job):
        with self.cond:
            self.job = job
            self.gen += 1
            self.last_status = None
            self.cond.notify_all()

    def set_active(self, active):
        with self.cond:
            if active != self.active:
                self.active = active
                self.gen += 1
                self.last_status = None
                self.cond.notify_all()

    def stop(self):
        with self.cond:
            self.quit = True
            self.gen += 1
            self.cond.notify_all()

    # --- thread ---
    def _status(self, status):
        if status != self.last_status:
            self.last_status = status
            self.post("status", status)

    def _alive(self, gen):
        return not self.quit and gen == self.gen

    def _sleep(self, gen, seconds):
        with self.cond:
            self.cond.wait_for(lambda: not self._alive(gen), timeout=seconds)

    def run(self):
        try:
            from irface.daemon import set_affinity
            set_affinity(self.cfg["models"]["cpu_affinity"])
        except (OSError, ValueError, ImportError):
            pass
        try:
            self.engine = Engine(self.cfg)
        except Exception as e:  # models missing or unreadable
            self.post("engine_error", str(e))
            return
        self.post("ready", None)
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.quit or (self.job is not None and self.active))
                if self.quit:
                    return
                gen, job = self.gen, self.job
            self._session(job, gen)
            if job.finished:
                with self.cond:
                    if self.job is job:
                        self.job = None
                self.post("finished", job)

    def _session(self, job, gen):
        c, app = self.cfg["camera"], self.cfg["app"]["camera"]
        if self.dev is None:
            self.dev = find_device(c)
        if self.dev is None:
            self._status("nocamera")
            return self._sleep(gen, app["privacy_poll_s"])
        if c["respect_privacy_switch"] and privacy_closed(self.dev):
            self._status("privacy")
            return self._sleep(gen, app["privacy_poll_s"])
        try:
            with Camera(c, self.dev, self.cfg["emitter"]) as cam:
                n = 0
                while self._alive(gen) and not job.finished:
                    img = cam.read()
                    if img is None:
                        self._status("noframes")
                        break
                    self._status("live")
                    self._frame(job, img)
                    n += 1
                    if job.frames_per_open and n >= job.frames_per_open:
                        break
        except OSError as e:
            self.dev = None
            self._status("busy" if e.errno in (errno.EBUSY, errno.EAGAIN) else "error")
            self._sleep(gen, app["busy_retry_s"])
        except RuntimeError:
            self.dev = None
            self._status("error")
            self._sleep(gen, app["busy_retry_s"])

    def _frame(self, job, img):
        t = time.monotonic()
        faces = self.engine.det.detect(img)
        h, w = img.shape[:2]
        disp = self.lut[img]
        f = faces[0] if faces else None
        info = FrameInfo(img=disp[:, ::-1].copy() if self.mirror else disp)
        if f is not None:
            box, kps = f.box.astype(np.float64), f.kps.astype(np.float64)
            if self.mirror:
                box = np.array([w - box[2], box[1], w - box[0], box[3]])
                kps = kps.copy()
                kps[:, 0] = w - kps[:, 0]
            info.face = FaceInfo(box=box, kps=kps, size=f.size)
        info.latency_ms = (time.monotonic() - t) * MS_PER_S
        job.process(self, img, f, info)
        self.post("frame", info)
