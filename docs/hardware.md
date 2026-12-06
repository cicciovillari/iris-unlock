# Hardware: check your IR camera and emitter

irface needs a **UVC infrared camera with an IR emitter**, the kind of camera used
by Windows Hello. This page shows how to check yours and how to adapt the config.
All commands are read-only unless noted.

## 1. Find the IR video node

```sh
sudo apt install v4l-utils
v4l2-ctl --list-devices
```

A Windows Hello laptop usually shows one USB camera with several `/dev/video*`
nodes: an RGB stream, an IR stream and one metadata node for each. On the tested
Lenovo Yoga Pro 7 all four nodes have the same name ("Integrated RGB Camera") and
belong to USB device `30c9:00c2` (Luxvisions):

```text
/dev/video0   RGB video
/dev/video1   RGB metadata
/dev/video2   IR video   (GREY 640x360)
/dev/video3   IR metadata (UVCM)
```

Check the formats of each node:

```sh
for d in /dev/video*; do echo "== $d"; v4l2-ctl -d "$d" --list-formats-ext; done
for d in /dev/video*; do echo "== $d"; v4l2-ctl -d "$d" --list-formats-meta; done
```

- The **IR node** offers a grayscale format, usually `GREY` (8-bit), sometimes
  `Y8`, `Y16` or similar. Note its resolution and frame rate.
- The **metadata node** of the same camera offers `UVCM` (UVC header with
  Microsoft metadata). irface uses it to know which frames are lit.

Set in `config.yaml`:

```yaml
camera:
  device: auto              # or the explicit node, e.g. /dev/video2
  name_match: "Integrated"  # part of /sys/class/video4linux/videoN/name
  pixel_format: GREY
  width: 640
  height: 360
  fps: 15
```

With `device: auto`, irface picks the first node whose name contains `name_match`
and that offers `pixel_format`. Node numbers can change between boots, so `auto` is
usually better than a fixed path.

> **Privacy shutter:** if your laptop has a camera shutter or kill switch, open it.
> On the tested laptop a closed shutter gives zero frames, and irface detects it
> through the V4L2 privacy control.

## 2. Check the image

Install irface (or run from the source tree with `IRFACE_LIB` pointing to it), then:

```sh
irface snap /tmp/irface-snap.png
```

Open the PNG. You should see a gray IR image of your face, clearly lit even in a
dark room, with a green box around it. If the image is very dark or the face is
only lit by room light, the emitter is not working: see the next steps.

You can also look at the raw stream with a viewer that supports V4L2 grayscale
(for example `ffplay -f v4l2 -input_format gray -video_size 640x360 -i /dev/video2`).
Without irface, the emitter is normally **off**, so the image will be dark in a dark
room. That is expected.

## 3. Find the emitter control (UVC extension unit and selector)

Windows turns the IR LED on through a vendor or Microsoft **UVC extension unit**
(XU). On Linux you must send the same control yourself. irface does it at every
camera open, with:

```yaml
emitter:
  enabled: true
  unit: 7          # bUnitID of the extension unit
  selector: 6      # control selector inside the unit
  value: "010302000000000000"   # bytes sent with UVC SET_CUR, in hex
```

### 3a. List the extension units

```sh
lsusb                                   # find your camera VENDOR:PRODUCT
sudo lsusb -v -d 30c9:00c2 | grep -A12 EXTENSION_UNIT
```

Look for units with this GUID, the **Microsoft camera extension (MSXU)**:

```text
guidExtensionCode  {0f3f95dc-2632-4c4e-92c9-a04782f43bc8}
```

On the tested camera there are two such units, one per stream. The IR one is unit
7:

```text
bUnitID          7
guidExtensionCode  {0f3f95dc-2632-4c4e-92c9-a04782f43bc8}
bNumControls     4
bControlSize     4
bmControls( 0)   0x26
bmControls( 1)   0x01
```

### 3b. Read the supported selectors

`bmControls` is a bit mask: **bit n means selector n+1 is supported**. For unit 7:

- byte 0 = `0x26` = binary `0010 0110` -> bits 1, 2, 5 -> selectors **2, 3, 6**
- byte 1 = `0x01` -> bit 8 -> selector **9**

Selector 6 is the one that drives the IR emitter on this camera. In Microsoft's
public UVC extension documentation, selector 6 of MSXU is the face authentication
control and selector 9 is the metadata control, so other Windows Hello cameras that
use MSXU are likely to use the same selector. Vendors can also use their own
extension units with other GUIDs; then you need to experiment.

To find which unit belongs to the IR stream when there are several, follow the
`baSourceID` chain in the `lsusb -v` output from the IR input terminal, or simply
try each candidate unit.

### 3c. Read the current value and its length

`uvcdynctrl` (package `uvcdynctrl`) or a small script can query the control. With
Python and the helper already in irface:

```python
# run as root from the repository root
import os, fcntl, struct, ctypes
from irface.camera import UVCIOC_CTRL_QUERY

UVC_GET_CUR, UVC_GET_LEN = 0x81, 0x85      # UVC request codes
DEV, UNIT, SELECTOR = "/dev/video2", 7, 6  # adapt to your camera

def query(fd, req, size):
    buf = ctypes.create_string_buffer(size)
    arg = struct.pack("BBBxH2xQ", UNIT, SELECTOR, req, size, ctypes.addressof(buf))
    fcntl.ioctl(fd, UVCIOC_CTRL_QUERY, bytearray(arg))
    return buf.raw

fd = os.open(DEV, os.O_RDWR)
length = struct.unpack("<H", query(fd, UVC_GET_LEN, 2))[0]
print("length", length, "current", query(fd, UVC_GET_CUR, length).hex())
os.close(fd)
```

On the tested camera the length is 9 bytes and the value at boot is
`010301000000000000` (emitter off).

### 3d. Pick the value

On the tested camera, the third byte selects the mode:

| Value | Mode |
|---|---|
| `010301000000000000` | off (default at boot) |
| `010302000000000000` | **alternating**: one frame lit, one dark (like Windows Hello) |
| `010303000000000000` | always on |

irface uses **alternating**. When pulsed, the LED is much stronger and the
exposure shorter, so the emitter lights the face even in bright rooms. Always on,
the face was lit mostly by the room, and scores were clearly lower (see
[benchmarks.md](benchmarks.md)). With alternating mode, keep the metadata node
enabled so that irface can drop the dark frames.

Put the values in `config.yaml`, restart the daemon and repeat `irface snap`:

```sh
sudo systemctl restart irfaced
irface snap /tmp/irface-snap.png
```

> **Careful:** sending random values to random extension units can confuse the
> camera firmware until the next reboot or power cycle. Change one thing at a time,
> and only write to units and selectors that the camera reports as supported.

The project [linux-enable-ir-emitter](https://github.com/EmixamPP/linux-enable-ir-emitter)
can search for a working control automatically. You can use the unit, selector and
value it finds in the irface config. Note that irface sends the control itself at
every camera open, because the camera turns the emitter off when the stream stops.

## 4. Check the frame metadata

With the emitter in alternating mode, irface needs the metadata node to tell lit
frames from dark frames. To see whether your camera sends the Microsoft
`FrameIllumination` item:

```sh
v4l2-ctl -d /dev/video3 --list-formats-meta    # should list 'UVCM'
```

If your camera has no metadata node, set the emitter to "always on" if possible, or
keep alternating mode and rely on the brightness fallback
(`camera.dark_frame_max_mean`), which only works in the dark.

## 5. CPU

On hybrid Intel CPUs (Alder Lake and newer, including Meteor Lake), irface pins
inference to the performance cores using `/sys/devices/cpu_core/cpus`. On other
CPUs set `models.cpu_affinity: all`, or a list such as `"0-7"`, and adjust
`models.threads` to the number of fast cores.
