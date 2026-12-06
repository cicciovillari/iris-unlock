"""Reusable springs (Adw.SpringAnimation) that can be retargeted on the fly."""
import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk  # noqa: E402


def params(spec):
    return Adw.SpringParams.new(spec["damping_ratio"], spec["mass"], spec["stiffness"])


def animations_enabled():
    s = Gtk.Settings.get_default()
    return s is None or s.props.gtk_enable_animations


class Spring:
    """Value that follows a target with a physical spring. Changing the target
    mid-way keeps the velocity (no jumps)."""

    def __init__(self, widget, spec, value=0.0, on_change=None):
        self.widget = widget
        self.params = params(spec)
        self.value = value
        self.target = value
        self.anim = None
        self.on_change = on_change

    def _set_value(self, v):
        self.value = v
        if self.on_change:
            self.on_change(v)
        self.widget.queue_draw()

    def set(self, target, velocity=None, jump=False, force=False):
        if target == self.target and velocity is None and not force:
            return
        self.target = target
        vel = 0.0
        if self.anim is not None:
            if self.anim.get_state() == Adw.AnimationState.PLAYING:
                vel = self.anim.get_velocity()
            self.anim.pause()
            self.anim = None
        if velocity is not None:
            vel = velocity
        if jump or not self.widget.get_mapped() or not animations_enabled():
            self._set_value(target)
            return
        a = Adw.SpringAnimation.new(self.widget, self.value, target, self.params,
                                    Adw.CallbackAnimationTarget.new(self._set_value))
        a.set_initial_velocity(vel)
        self.anim = a
        a.play()

    def kick(self, velocity):
        """Kick in place: oscillate around the current value (shake)."""
        self.set(self.target, velocity=velocity, force=True)

    def jump(self, value):
        self.set(value, jump=True, force=True)


class Clock:
    """Continuous time from the frame clock, for rotations and breathing
    effects (only while the widget is visible)."""

    def __init__(self, widget):
        self.widget = widget
        self.t = 0.0
        self._id = widget.add_tick_callback(self._tick)

    def _tick(self, widget, clock):
        from .settings import US_PER_S
        self.t = clock.get_frame_time() / US_PER_S
        if animations_enabled():
            widget.queue_draw()
        return True
