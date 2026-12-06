"""IR camera access through V4L2."""
import fcntl
import glob
import os
import struct
import subprocess

import ctypes
import mmap
import select

import numpy as np

# V4L2 interface codes (linux/videodev2.h)
V4L2_CID_PRIVACY = 0x009A0910
VIDIOC_G_CTRL = 0xC008561B
# V4L2 structs and ioctls for mmap streaming (64-bit ABI)
V4L2_BUF_TYPE_VIDEO_CAPTURE = 1
V4L2_MEMORY_MMAP = 1
V4L2_FORMAT_SIZE = 208
V4L2_FORMAT_PIX_OFFSET = 8
V4L2_PIX_BPL_OFFSET = 16
V4L2_BUFFER_SIZE = 88
V4L2_BUF_MEMORY_OFFSET = 60
V4L2_BUF_M_OFFSET = 64
V4L2_BUF_LENGTH_OFFSET = 72
VIDIOC_S_FMT = 0xC0D05605
VIDIOC_S_PARM = 0xC0CC5616
V4L2_STREAMPARM_SIZE = 204
V4L2_PARM_TIMEPERFRAME_OFFSET = 12
VIDIOC_REQBUFS = 0xC0145608
VIDIOC_QUERYBUF = 0xC0585609
VIDIOC_QBUF = 0xC058560F
VIDIOC_DQBUF = 0xC0585611
VIDIOC_STREAMON = 0x40045612
VIDIOC_STREAMOFF = 0x40045613
V4L2_BUF_TYPE_META_CAPTURE = 13
V4L2_META_FORMAT_OFFSET = 8
V4L2_BUF_SEQUENCE_OFFSET = 56
# linux/uvcvideo.h
UVCIOC_CTRL_QUERY = 0xC0107521
UVC_SET_CUR = 0x01
# uvcvideo metadata block (struct uvc_meta_buf): ns(8) sof(2), then the UVC
# payload header (bHeaderLength, bmHeaderInfo, PTS, SCR, Microsoft data)
UVC_META_BLOCK_PREFIX = 10
UVC_HEADER_FIXED = 2
UVC_HEADER_PTS = 0x04
UVC_HEADER_SCR = 0x08
UVC_PTS_SIZE = 4
UVC_SCR_SIZE = 6
# Microsoft metadata (KSCAMERA_METADATA_ITEMHEADER: MetadataId, Size)
MS_META_ITEM_HEADER = 8
MS_META_FRAME_ILLUMINATION = 6
MS_META_ILLUMINATION_ON = 0x1
MS_META_FLAGS_SIZE = 4


def _xu_query(fd, unit, selector, query, data):
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    arg = struct.pack("BBBxH2xQ", unit, selector, query, len(data), ctypes.addressof(buf))
    fcntl.ioctl(fd, UVCIOC_CTRL_QUERY, bytearray(arg))
    return buf.raw


def set_emitter(dev, cfg):
    """Turn on the IR illuminator. This must be done at every open: when the
    stream stops, the camera turns it off even if the control still reads "on"."""
    if not cfg["enabled"]:
        return True
    want = bytes.fromhex(cfg["value"])
    fd = os.open(dev, os.O_RDWR)
    try:
        _xu_query(fd, cfg["unit"], cfg["selector"], UVC_SET_CUR, want)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def privacy_closed(dev):
    """True if the camera privacy switch/shutter is closed."""
    try:
        fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        buf = bytearray(struct.pack("Ii", V4L2_CID_PRIVACY, 0))
        fcntl.ioctl(fd, VIDIOC_G_CTRL, buf)
        return struct.unpack("Ii", buf)[1] != 0
    except OSError:
        return False
    finally:
        os.close(fd)


def _meta_formats(dev):
    return subprocess.run(["v4l2-ctl", "-d", dev, "--list-formats-meta"],
                          capture_output=True, text=True).stdout


def find_meta_device(cfg, dev):
    """UVC metadata node of the same camera as dev that offers the requested
    format (UVCM = UVC header with the Microsoft metadata, as on Windows)."""
    if cfg["device"] != "auto":
        return cfg["device"]
    base = os.path.basename(dev)
    try:
        parent = os.path.realpath(f"/sys/class/video4linux/{base}/device")
    except OSError:
        return None
    for node in sorted(glob.glob("/sys/class/video4linux/video*"),
                       key=lambda p: int(p.rsplit("video", 1)[1])):
        name = os.path.basename(node)
        if name == base or os.path.realpath(os.path.join(node, "device")) != parent:
            continue
        cand = "/dev/" + name
        if f"'{cfg['format']}'" in _meta_formats(cand):
            return cand
    return None


def parse_illumination(m):
    """Parse a metadata buffer: True/False from the Microsoft
    FrameIllumination item, None if it is missing. The parsed part is zeroed
    because uvcvideo reports a wrong bytesused and a reused buffer keeps old
    data."""
    lit = None
    off = 0
    size = len(m)
    while off + UVC_META_BLOCK_PREFIX + UVC_HEADER_FIXED <= size:
        hlen = m[off + UVC_META_BLOCK_PREFIX]
        if hlen < UVC_HEADER_FIXED:
            break
        info = m[off + UVC_META_BLOCK_PREFIX + 1]
        end = off + UVC_META_BLOCK_PREFIX + hlen
        if end > size:
            break
        p = off + UVC_META_BLOCK_PREFIX + UVC_HEADER_FIXED
        p += UVC_PTS_SIZE if info & UVC_HEADER_PTS else 0
        p += UVC_SCR_SIZE if info & UVC_HEADER_SCR else 0
        while p + MS_META_ITEM_HEADER <= end:
            mid, isize = struct.unpack_from("<II", m, p)
            if isize < MS_META_ITEM_HEADER or p + isize > end:
                break
            if mid == MS_META_FRAME_ILLUMINATION and isize >= MS_META_ITEM_HEADER + MS_META_FLAGS_SIZE:
                flags = struct.unpack_from("<I", m, p + MS_META_ITEM_HEADER)[0]
                lit = bool(flags & MS_META_ILLUMINATION_ON)
            p += isize
        off = end
    if off:
        m[:off] = bytes(off)
    return lit


def find_device(cfg):
    if cfg["device"] != "auto":
        return cfg["device"]
    for node in sorted(glob.glob("/sys/class/video4linux/video*"),
                       key=lambda p: int(p.rsplit("video", 1)[1])):
        try:
            name = open(os.path.join(node, "name")).read()
        except OSError:
            continue
        if cfg["name_match"] not in name:
            continue
        dev = "/dev/" + os.path.basename(node)
        out = subprocess.run(["v4l2-ctl", "-d", dev, "--list-formats"],
                             capture_output=True, text=True).stdout
        if f"'{cfg['pixel_format']}'" in out:
            return dev
    return None


class Camera:
    """IR camera through raw V4L2 (mmap): opens in about 1/3 of the time
    OpenCV needs. It turns on the emitter and returns only illuminated frames.
    Like Windows Hello, it knows which frames are lit from the Microsoft
    FrameIllumination metadata that the camera puts in the UVC header of every
    frame (metadata node, UVCM format), not from brightness (in daylight the
    unlit frames are not black)."""

    def __init__(self, cfg, dev, emitter_cfg):
        self.c = cfg
        self.e = emitter_cfg
        self.dev = dev
        self.fd = None
        self.maps = []
        self.mfd = None
        self.mmaps = []
        self.illum = {}
        self.meta_seq = -1

    def __enter__(self):
        set_emitter(self.dev, self.e)
        try:
            self._start_meta()
            self.fd = os.open(self.dev, os.O_RDWR | os.O_NONBLOCK)
            self._start()
        except Exception:
            self.__exit__()
            raise
        return self

    def _start(self):
        c = self.c
        fourcc = struct.unpack("<I", c["pixel_format"].encode())[0]
        fmt = bytearray(V4L2_FORMAT_SIZE)
        struct.pack_into("I", fmt, 0, V4L2_BUF_TYPE_VIDEO_CAPTURE)
        struct.pack_into("III", fmt, V4L2_FORMAT_PIX_OFFSET, c["width"], c["height"], fourcc)
        fcntl.ioctl(self.fd, VIDIOC_S_FMT, fmt)
        w, h, got = struct.unpack_from("III", fmt, V4L2_FORMAT_PIX_OFFSET)
        bpl = struct.unpack_from("I", fmt, V4L2_FORMAT_PIX_OFFSET + V4L2_PIX_BPL_OFFSET)[0]
        if got != fourcc:
            raise RuntimeError(f"{self.dev} does not support {c['pixel_format']}")
        self.w, self.h, self.bpl = w, h, bpl or w
        parm = bytearray(V4L2_STREAMPARM_SIZE)
        struct.pack_into("I", parm, 0, V4L2_BUF_TYPE_VIDEO_CAPTURE)
        struct.pack_into("II", parm, V4L2_PARM_TIMEPERFRAME_OFFSET, 1, c["fps"])
        fcntl.ioctl(self.fd, VIDIOC_S_PARM, parm)
        req = bytearray(struct.pack("IIII4x", c["buffers"], V4L2_BUF_TYPE_VIDEO_CAPTURE,
                                    V4L2_MEMORY_MMAP, 0))
        fcntl.ioctl(self.fd, VIDIOC_REQBUFS, req)
        for i in range(struct.unpack_from("I", req, 0)[0]):
            buf = self._buf(i)
            fcntl.ioctl(self.fd, VIDIOC_QUERYBUF, buf)
            off = struct.unpack_from("I", buf, V4L2_BUF_M_OFFSET)[0]
            length = struct.unpack_from("I", buf, V4L2_BUF_LENGTH_OFFSET)[0]
            self.maps.append(mmap.mmap(self.fd, length, mmap.MAP_SHARED,
                                       mmap.PROT_READ | mmap.PROT_WRITE, offset=off))
            fcntl.ioctl(self.fd, VIDIOC_QBUF, buf)
        fcntl.ioctl(self.fd, VIDIOC_STREAMON, struct.pack("I", V4L2_BUF_TYPE_VIDEO_CAPTURE))

    def _start_meta(self):
        """Open the metadata node before the video node, so that the first
        frame also has its FrameIllumination. Without the node, fall back to
        brightness."""
        mc = self.c["metadata"]
        if not (self.e["enabled"] and mc["enabled"]):
            return
        mdev = find_meta_device(mc, self.dev)
        if mdev is None:
            return
        self.mfd = os.open(mdev, os.O_RDWR | os.O_NONBLOCK)
        try:
            fmt = bytearray(V4L2_FORMAT_SIZE)
            struct.pack_into("I", fmt, 0, V4L2_BUF_TYPE_META_CAPTURE)
            struct.pack_into("<I", fmt, V4L2_META_FORMAT_OFFSET,
                             struct.unpack("<I", mc["format"].encode())[0])
            fcntl.ioctl(self.mfd, VIDIOC_S_FMT, fmt)
            req = bytearray(struct.pack("IIII4x", mc["buffers"], V4L2_BUF_TYPE_META_CAPTURE,
                                        V4L2_MEMORY_MMAP, 0))
            fcntl.ioctl(self.mfd, VIDIOC_REQBUFS, req)
            for i in range(struct.unpack_from("I", req, 0)[0]):
                buf = self._buf(i, V4L2_BUF_TYPE_META_CAPTURE)
                fcntl.ioctl(self.mfd, VIDIOC_QUERYBUF, buf)
                off = struct.unpack_from("I", buf, V4L2_BUF_M_OFFSET)[0]
                length = struct.unpack_from("I", buf, V4L2_BUF_LENGTH_OFFSET)[0]
                m = mmap.mmap(self.mfd, length, mmap.MAP_SHARED,
                              mmap.PROT_READ | mmap.PROT_WRITE, offset=off)
                m[:] = bytes(length)
                self.mmaps.append(m)
                fcntl.ioctl(self.mfd, VIDIOC_QBUF, buf)
            fcntl.ioctl(self.mfd, VIDIOC_STREAMON, struct.pack("I", V4L2_BUF_TYPE_META_CAPTURE))
        except OSError:
            self._stop_meta()

    @staticmethod
    def _buf(index, kind=V4L2_BUF_TYPE_VIDEO_CAPTURE):
        b = bytearray(V4L2_BUFFER_SIZE)
        struct.pack_into("II", b, 0, index, kind)
        struct.pack_into("I", b, V4L2_BUF_MEMORY_OFFSET, V4L2_MEMORY_MMAP)
        return b

    def _drain_meta(self, timeout):
        """Read the pending metadata: frame sequence -> illuminated."""
        r, _, _ = select.select([self.mfd], [], [], timeout)
        while r:
            buf = self._buf(0, V4L2_BUF_TYPE_META_CAPTURE)
            try:
                fcntl.ioctl(self.mfd, VIDIOC_DQBUF, buf)
            except BlockingIOError:
                return
            i = struct.unpack_from("I", buf, 0)[0]
            seq = struct.unpack_from("I", buf, V4L2_BUF_SEQUENCE_OFFSET)[0]
            self.illum[seq] = parse_illumination(self.mmaps[i])
            self.meta_seq = max(self.meta_seq, seq)
            fcntl.ioctl(self.mfd, VIDIOC_QBUF, buf)

    def _lit(self, seq):
        """Illuminator state for frame seq (uvcvideo copies the video frame
        sequence into the metadata). None = no metadata."""
        if self.meta_seq < seq:
            self._drain_meta(0)
        if self.meta_seq < seq:
            self._drain_meta(self.c["read_timeout_s"])
        for old in [k for k in self.illum if k < seq]:
            del self.illum[old]
        return self.illum.pop(seq, None)

    def _read_seq(self):
        r, _, _ = select.select([self.fd], [], [], self.c["read_timeout_s"])
        if not r:
            return None, None
        buf = self._buf(0)
        try:
            fcntl.ioctl(self.fd, VIDIOC_DQBUF, buf)
        except BlockingIOError:
            return None, None
        i = struct.unpack_from("I", buf, 0)[0]
        seq = struct.unpack_from("I", buf, V4L2_BUF_SEQUENCE_OFFSET)[0]
        m = self.maps[i]
        frame = np.frombuffer(m, np.uint8, self.bpl * self.h).reshape(self.h, self.bpl)
        frame = frame[:, :self.w].copy()
        fcntl.ioctl(self.fd, VIDIOC_QBUF, buf)
        return seq, frame

    def read_raw(self):
        return self._read_seq()[1]

    def read(self):
        """Next illuminated frame (skips frames with the emitter off)."""
        frame = None
        for _ in range(self.c["max_skipped_frames"] + 1):
            seq, frame = self._read_seq()
            if frame is None:
                return None
            if not self.e["enabled"]:
                return frame
            lit = self._lit(seq) if self.mfd is not None else None
            if lit is None:
                # without metadata: only reliable in the dark (unlit frames almost black)
                lit = frame.mean() > self.c["dark_frame_max_mean"]
            if lit:
                return frame
        return frame

    def _stop_meta(self):
        if self.mfd is None:
            return
        try:
            fcntl.ioctl(self.mfd, VIDIOC_STREAMOFF, struct.pack("I", V4L2_BUF_TYPE_META_CAPTURE))
        except OSError:
            pass
        for m in self.mmaps:
            m.close()
        self.mmaps = []
        os.close(self.mfd)
        self.mfd = None
        self.illum = {}
        self.meta_seq = -1

    def __exit__(self, *a):
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, VIDIOC_STREAMOFF,
                            struct.pack("I", V4L2_BUF_TYPE_VIDEO_CAPTURE))
            except OSError:
                pass
            for m in self.maps:
                m.close()
            self.maps = []
            os.close(self.fd)
            self.fd = None
        self._stop_meta()
