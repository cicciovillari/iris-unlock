# Benchmarks

All numbers were measured by the author on one laptop, in normal daily use. They
are indicative, not a formal evaluation: there is one enrolled user and a small
number of other people.

## Test system

| | |
|---|---|
| Laptop | Lenovo Yoga Pro 7 14IMH9 (model 83E2) |
| CPU | Intel Core Ultra 7 155H (Meteor Lake, 6 P-cores + 8 E-cores + 2 LP E-cores) |
| OS | Ubuntu 26.04, GNOME 50 on Wayland, GDM |
| IR camera | Luxvisions `30c9:00c2`, IR node GREY 640x360 at 15 fps, emitter in alternating mode (7.5 lit frames per second) |
| Runtime | Python 3, ONNX Runtime (CPU execution provider), 6 threads, P-cores only |
| Models | InsightFace buffalo_l: SCRFD `det_10g` + ArcFace `w600k_r50` |

## Speed

| Measure | Result |
|---|---|
| Time to unlock, controlled run (16 x `sudo`, looking at the screen) | median **558 ms**, 532-666 ms, always **2 frames** |
| Time to unlock, daily use (153 real unlocks in 3 days) | median **620 ms** (`sudo` 573 ms, lock screen 828 ms), fastest 455 ms |
| First frame after opening the camera (raw V4L2 `mmap` reader) | about **0.2 s** |
| First frame with OpenCV `VideoCapture` (earlier prototype) | about 3 times slower |
| Detection + recognition per frame in the daemon (P-cores, warm models) | about **85 ms** (from development notes) |
| `irface test` per frame | 300-470 ms: it runs its own cold engine, not the daemon, so it is slower and not representative |
| Same inference on E-cores / LP E-cores | 2-3 times slower (reason for `cpu_affinity: performance`) |
| Shell freeze when GNOME re-enables all extensions on unlock | about 1.5 s before the fix; removed by enabling extensions one per frame |

Inference at about 85 ms per frame is already close to the rate of lit frames
(7.5 per second in alternating mode), so a faster emitter mode would not make
unlocking faster.

## Recognition scores

Score = mean cosine similarity between the live embedding and the 3 most similar
enrolled samples (`auth.top_k: 3`).

| Who | Score range |
|---|---|
| Enrolled owner | **0.84 - 0.94** during development; **0.73 - 0.79** in the controlled run (office light); daily median 0.77 |
| Other people (strangers) | **0.04 - 0.11** |
| Default threshold | **0.60** |

There is a wide margin on both sides of the threshold on this hardware. Unlock
needs 2 frames at or above the threshold (`auth.frames_required: 2`).

## Emitter mode: alternating vs always on

Same person, same office, same day:

| Emitter mode | Median score | Worst cases | Speed |
|---|---|---|---|
| Always on | 0.70 | 0.46 | no gain |
| **Alternating (default)** | **0.80** | **0.68** | |

In alternating mode the LED is pulsed: it is much brighter and the exposure is
shorter, so the face is lit by the emitter instead of by the room (no backlight, no
eyes in shadow). This is also what Windows Hello does.

## How to measure on your laptop

```sh
sudo scripts/benchmark-log.py             # tables from your score log: median, p90, p99, frames
```

The percentiles are set in `config.yaml` (`benchmark.percentiles`). The script
prints statistics only: no user names, no timestamps.

Controlled run like the one above (look at the screen; face only, because
stdin is empty and no password can be typed):

```sh
for i in $(seq 15); do sudo -k; sudo -S true </dev/null && echo ok; sleep 1; done
sudo scripts/benchmark-log.py
```

```sh
sudo irface test          # live score, face size, brightness, contrast, ms per frame
sudo tail -f /var/log/irface/scores.log   # one JSON line per real authentication
```

Each line of `scores.log` contains the result, the best score, the number of
frames and the total time (`dt`) of one authentication. Do not publish this file:
it is a log of your own authentications.
