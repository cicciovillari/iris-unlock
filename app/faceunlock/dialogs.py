"""Account password dialog (to save or delete the face)."""
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .client import DaemonError  # noqa: E402
from .motion import Spring  # noqa: E402

# reply reason sent by irfaced for a wrong password (irface/daemon.py)
WRONG_PASSWORD = "wrong password"


class PasswordDialog(Adw.Dialog):
    """Ask for the password and check it through the service (off the main
    thread). Wrong password: horizontal shake, the dialog stays open.

    request(password) -> service reply (runs in a thread);
    on_done(reply) is called on the main thread after a success.
    """

    def __init__(self, cfg, heading, body, action, destructive, request, on_done, icon):
        super().__init__()
        self.cfg, self.request, self.on_done = cfg, request, on_done
        lay = cfg["app"]["layout"]
        self.margin = lay["page_margin_px"]
        self.set_title(heading)
        self.set_content_width(cfg["app"]["window"]["min_width_px"] + lay["page_margin_px"] * 2)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=lay["spacing_px"])
        box.set_margin_top(lay["page_margin_px"])
        box.set_margin_bottom(lay["page_margin_px"])
        self.box = box
        self._margins(0.0)

        img = Gtk.Image.new_from_icon_name(icon)
        img.set_pixel_size(cfg["app"]["style"]["status_icon_px"])
        img.add_css_class("dialog-icon")
        box.append(img)
        title = Gtk.Label(label=heading, wrap=True, justify=Gtk.Justification.CENTER)
        title.add_css_class("title-2")
        box.append(title)
        text = Gtk.Label(label=body, wrap=True, justify=Gtk.Justification.CENTER)
        text.add_css_class("dim-label")
        box.append(text)

        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lst.add_css_class("boxed-list")
        lst.set_margin_top(lay["small_spacing_px"])
        self.entry = Adw.PasswordEntryRow(title="Password")
        self.entry.connect("entry-activated", lambda *a: self._submit())
        self.entry.connect("changed", lambda *a: self._clear_error())
        lst.append(self.entry)
        box.append(lst)

        self.error = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.error.add_css_class("warning")
        self.reveal = Gtk.Revealer(child=self.error,
                                   transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                                   transition_duration=cfg["app"]["motion"]["crossfade_ms"])
        box.append(self.reveal)

        buttons = Gtk.Box(spacing=lay["spacing_px"], homogeneous=True)
        buttons.set_margin_top(lay["small_spacing_px"])
        cancel = Gtk.Button(label="Cancel")
        cancel.add_css_class("pill")
        cancel.connect("clicked", lambda *a: self.close())
        self.ok = Gtk.Button()
        self.ok.add_css_class("pill")
        self.ok.add_css_class("destructive-action" if destructive else "suggested-action")
        self.ok_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                                  transition_duration=cfg["app"]["motion"]["crossfade_ms"])
        self.ok_stack.add_named(Gtk.Label(label=action), "label")
        self.ok_stack.add_named(Adw.Spinner(), "spin")
        self.ok.set_child(self.ok_stack)
        self.ok.connect("clicked", lambda *a: self._submit())
        buttons.append(cancel)
        buttons.append(self.ok)
        box.append(buttons)

        view = Adw.ToolbarView()
        hb = Adw.HeaderBar(show_title=False)
        view.add_top_bar(hb)
        view.set_content(box)
        self.set_child(view)
        self.set_default_widget(self.ok)
        self.set_focus(self.entry)
        self.shake = Spring(self, cfg["app"]["motion"]["shake_spring"], 0.0, self._margins)
        self.busy = False

    def _margins(self, x):
        m = self.margin
        x = max(-m, min(x, m))
        self.box.set_margin_start(int(round(m + x)))
        self.box.set_margin_end(int(round(m - x)))

    def _clear_error(self):
        self.reveal.set_reveal_child(False)
        self.entry.remove_css_class("warning")

    def _set_busy(self, busy):
        self.busy = busy
        self.ok_stack.set_visible_child_name("spin" if busy else "label")
        self.entry.set_sensitive(not busy)
        self.ok.set_sensitive(not busy)
        self.set_can_close(not busy)

    def _submit(self):
        pw = self.entry.get_text()
        if self.busy or not pw:
            return
        self._set_busy(True)

        def work():
            try:
                reply = self.request(pw)
            except DaemonError as e:
                reply = {"ok": False, "reason": str(e), "daemon": True}
            GLib.idle_add(self._reply, reply)
        threading.Thread(target=work, daemon=True).start()

    def _reply(self, reply):
        self._set_busy(False)
        if reply.get("ok"):
            self.close()
            self.on_done(reply)
            return
        reason = reply.get("reason", "")
        if reason == WRONG_PASSWORD:
            self.error.set_label("Wrong password, try again")
            self.entry.set_text("")
            self.entry.add_css_class("warning")
            self.set_focus(self.entry)
        else:
            self.error.set_label(reason.capitalize() if reason else "The operation failed")
        self.reveal.set_reveal_child(True)
        self.shake.kick(self.cfg["app"]["motion"]["shake_velocity_px_s"])
