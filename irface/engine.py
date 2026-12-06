"""Face detection (SCRFD) and recognition (ArcFace) on IR images."""
import os
from contextlib import contextmanager
from dataclasses import dataclass

import cv2
import numpy as np

# interface codes
ORT_LOG_ERROR = 3        # onnxruntime: show errors only
NUM_KPS = 5              # SCRFD keypoints: eyes, nose, mouth corners
STDERR_FD = 2


@contextmanager
def _quiet_stderr():
    """Debian's onnxruntime prints hundreds of schema warnings when a model is
    loaded: hide them."""
    fd = os.dup(STDERR_FD)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, STDERR_FD)
    try:
        yield
    finally:
        os.dup2(fd, STDERR_FD)
        os.close(fd)
        os.close(null)


def _session(path, threads):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.log_severity_level = ORT_LOG_ERROR
    with _quiet_stderr():
        return ort.InferenceSession(path, sess_options=opts,
                                    providers=["CPUExecutionProvider"])


@dataclass
class Face:
    box: np.ndarray      # x1, y1, x2, y2
    kps: np.ndarray      # 5 x 2
    score: float

    @property
    def size(self):
        return float(min(self.box[2] - self.box[0], self.box[3] - self.box[1]))


class Detector:
    def __init__(self, cfg, models_dir, threads):
        self.c = cfg
        self.sess = _session(os.path.join(models_dir, cfg["model"]), threads)
        self.inp = self.sess.get_inputs()[0].name
        self.w, self.h = cfg["input_width"], cfg["input_height"]
        self.strides = cfg["strides"]
        self.na = cfg["anchors_per_cell"]
        self.centers = {}
        for s in self.strides:
            gh, gw = self.h // s, self.w // s
            xy = np.stack(np.mgrid[:gh, :gw][::-1], axis=-1).reshape(-1, 2) * s
            self.centers[s] = np.repeat(xy, self.na, axis=0).astype(np.float32)

    def detect(self, img):
        """img: BGR or grayscale. Returns faces sorted from the largest."""
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        ih, iw = img.shape[:2]
        scale = min(self.w / iw, self.h / ih)
        nw, nh = int(round(iw * scale)), int(round(ih * scale))
        canvas = np.zeros((self.h, self.w, 3), np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh)) if scale != 1 else img
        blob = cv2.dnn.blobFromImage(canvas, 1.0 / self.c["std"], (self.w, self.h),
                                     (self.c["mean"],) * 3, swapRB=True)
        out = self.sess.run(None, {self.inp: blob})
        n = len(self.strides)
        boxes, kpss, scores = [], [], []
        for i, s in enumerate(self.strides):
            sc = out[i].reshape(-1)
            keep = np.where(sc >= self.c["score_threshold"])[0]
            if keep.size == 0:
                continue
            ctr = self.centers[s][keep]
            d = out[i + n][keep] * s
            k = out[i + 2 * n][keep].reshape(-1, NUM_KPS, 2) * s
            boxes.append(np.hstack([ctr - d[:, :2], ctr + d[:, 2:]]))
            kpss.append(k + ctr[:, None, :])
            scores.append(sc[keep])
        if not boxes:
            return []
        boxes = np.vstack(boxes) / scale
        kpss = np.vstack(kpss) / scale
        scores = np.concatenate(scores)
        wh = boxes[:, 2:] - boxes[:, :2]
        idx = cv2.dnn.NMSBoxes(np.hstack([boxes[:, :2], wh]).tolist(), scores.tolist(),
                               self.c["score_threshold"], self.c["nms_threshold"])
        faces = [Face(boxes[i], kpss[i], float(scores[i])) for i in np.array(idx).reshape(-1)]
        faces.sort(key=lambda f: f.size, reverse=True)
        return faces


class Recognizer:
    def __init__(self, cfg, models_dir, threads):
        self.c = cfg
        self.sess = _session(os.path.join(models_dir, cfg["model"]), threads)
        self.inp = self.sess.get_inputs()[0].name
        self.size = cfg["input_size"]
        self.dim = self.sess.get_outputs()[0].shape[-1]
        self.template = np.array(cfg["template"], np.float32)

    def align(self, img, face):
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        m, _ = cv2.estimateAffinePartial2D(face.kps.astype(np.float32), self.template,
                                           method=cv2.LMEDS)
        return cv2.warpAffine(img, m, (self.size, self.size), borderValue=0)

    def embed(self, img, face):
        crop = self.align(img, face)
        blob = cv2.dnn.blobFromImage(crop, 1.0 / self.c["std"], (self.size, self.size),
                                     (self.c["mean"],) * 3, swapRB=True)
        e = self.sess.run(None, {self.inp: blob})[0][0]
        return e / np.linalg.norm(e)


class Engine:
    def __init__(self, cfg):
        md, th = cfg["paths"]["models_dir"], cfg["models"]["threads"]
        self.det = Detector({**cfg["detector"], "model": cfg["models"]["detector"]}, md, th)
        self.rec = Recognizer({**cfg["recognizer"], "model": cfg["models"]["recognizer"]}, md, th)
        # the first inference is slow: run it now on a blank image
        c = cfg["camera"]
        blank = np.zeros((c["height"], c["width"]), np.uint8)
        self.det.detect(blank)
        self.rec.embed(blank, Face(np.zeros(4), self.rec.template.copy(), 0.0))


def face_stats(gray, face):
    """Brightness and contrast of the face area (IR check)."""
    h, w = gray.shape[:2]
    x1, y1, x2, y2 = face.box.astype(int)
    roi = gray[max(y1, 0):min(y2, h), max(x1, 0):min(x2, w)]
    if roi.size == 0:
        return 0.0, 0.0
    return float(roi.mean()), float(roi.std())


def match(embeddings, e, top_k):
    sims = embeddings @ e
    k = min(top_k, sims.size)
    return float(np.sort(sims)[-k:].mean())
