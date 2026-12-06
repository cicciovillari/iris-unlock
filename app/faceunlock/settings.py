"""App configuration (the app: section of config.yaml) and small helpers."""
import os
import sys

APP_ID = "io.github.cicciovillari.FaceUnlock"
APP_NAME = "Face Unlock"

# unit conversions
MS_PER_S = 1000.0
US_PER_S = 1_000_000.0
BYTE_MAX = 255.0


def setup_paths():
    """Make the irface package importable (installed copy or sources)."""
    sys.path.insert(0, os.environ.get("IRFACE_LIB", "/usr/local/lib/irface"))


def _merge(base, over):
    """Merge two configs: values in `over` win, missing keys come from
    `base`."""
    if not isinstance(base, dict) or not isinstance(over, dict):
        return over
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(base.get(k), v) if k in base else v
    return out


def load():
    """System config; missing keys (e.g. the app: section in an
    /etc/irface/config.yaml installed before the app) come from the config
    shipped with the app."""
    import yaml
    from irface.core import load_config
    cfg = load_config()
    here = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    for name in ("defaults.yaml", os.path.join(os.pardir, "config.yaml")):
        path = os.path.join(here, name)
        if os.path.exists(path):
            with open(path) as f:
                return _merge(yaml.safe_load(f), cfg)
    return cfg


def rgba(spec, accent=None):
    """Color from a CSS string; "accent" = system accent color."""
    from gi.repository import Gdk
    if spec == "accent" and accent is not None:
        return accent.copy()
    c = Gdk.RGBA()
    c.parse(spec)
    return c


def mix(a, b, t):
    from gi.repository import Gdk
    return Gdk.RGBA(red=a.red + (b.red - a.red) * t, green=a.green + (b.green - a.green) * t,
                    blue=a.blue + (b.blue - a.blue) * t, alpha=a.alpha + (b.alpha - a.alpha) * t)


def with_alpha(c, alpha):
    from gi.repository import Gdk
    return Gdk.RGBA(red=c.red, green=c.green, blue=c.blue, alpha=c.alpha * alpha)


def fmt_num(x, digits):
    """Number with a fixed count of decimals."""
    return f"{x:.{digits}f}"
