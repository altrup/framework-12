#!/usr/bin/env python3
"""Turn this laptop into a Bluetooth LE keyboard, touchpad, touchscreen, and pen tablet.

Run it in a terminal. When a host connects, press Enter to forward the keyboard and the touchpad.
Until you exit, the laptop screen is off, the touchscreen is blocked, and the laptop does not suspend.
Exit: both Ctrl keys (or Ctrl+C before you press Enter).
"""
import fcntl
import glob
import os
import signal
import struct
import subprocess
import sys
import tempfile
import termios
from types import SimpleNamespace
from unittest import mock

import dbus
import dbus.lowlevel
import dbus.mainloop.glib
import dbus.service
import evdev
from evdev import ecodes as e
from gi.repository import GLib, GLibUnix

KEYBOARD = "AT Translated Set 2 keyboard"
TOUCHPAD = "PIXA3854:00 093A:0239 Touchpad"
TOUCHSCREEN = "ILIT2901:00 222A:5539"
PANEL = "eDP-1"
POINTER_SPEED = 20  # mouse counts per mm of finger travel
SCROLL_MM = 5  # finger travel per wheel step
NATURAL_SCROLL = True  # set to False if the host also reverses the wheel
TAP_SECONDS = 0.2
PEN_INTERVAL = 0.0075  # the pen reports faster than Bluetooth can send
TAP_MM = 2
ADAPTER = "/org/bluez/hci0"
MT_TOOL_PALM = 2  # from linux/input.h; evdev does not export it
EXIT_CHORD = {e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL}
SUDO_PROMPT = "Password for %u, to read the input devices, keep the keyboard on, and speed up Bluetooth: "
LINK_INTERVAL = (6, 12)  # min and max time between Bluetooth packets, in 1.25 ms units
MAX_FINGERS = 4  # the report map for 5 is too long for Bluetooth LE
SCREEN_FINGERS = 5
MODES = {
    "k": "keyboard and touchpad",
    "t": "keyboard, touchpad, pen, and touchscreen",
    "p": "pen and touchscreen only",
}

MODIFIERS = [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_LEFTALT, e.KEY_LEFTMETA,
             e.KEY_RIGHTCTRL, e.KEY_RIGHTSHIFT, e.KEY_RIGHTALT, e.KEY_RIGHTMETA]
# HID keyboard usages in order from 0x04; "-" is a usage with no key on this keyboard.
_USAGE_NAMES = (
    list("ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890")
    + "ENTER ESC BACKSPACE TAB SPACE MINUS EQUAL LEFTBRACE RIGHTBRACE BACKSLASH -"
      " SEMICOLON APOSTROPHE GRAVE COMMA DOT SLASH CAPSLOCK"
      " F1 F2 F3 F4 F5 F6 F7 F8 F9 F10 F11 F12 SYSRQ SCROLLLOCK PAUSE"
      " INSERT HOME PAGEUP DELETE END PAGEDOWN RIGHT LEFT DOWN UP NUMLOCK"
      " KPSLASH KPASTERISK KPMINUS KPPLUS KPENTER"
      " KP1 KP2 KP3 KP4 KP5 KP6 KP7 KP8 KP9 KP0 KPDOT 102ND COMPOSE".split()
)
USAGE = {getattr(e, "KEY_" + n): 4 + i for i, n in enumerate(_USAGE_NAMES) if n != "-"}
FINGERS = {e.BTN_TOOL_FINGER: 1, e.BTN_TOOL_DOUBLETAP: 2, e.BTN_TOOL_TRIPLETAP: 3,
           e.BTN_TOOL_QUADTAP: 4, e.BTN_TOOL_QUINTTAP: 5}

# Report ID 1, keyboard: 8 modifier bits, 1 reserved byte, 6 key slots; 5 LED bits out.
# Report ID 2, mouse: 3 button bits, then relative x, y, and wheel as signed bytes.
REPORT_MAP = bytes.fromhex(
    "05010906a1018501"
    "050719e029e715002501750195088102"
    "950175088101"
    "950575010508190129059102"
    "950175039101"
    "95067508150026ff000507190029ff8100"
    "c0"
    "05010902a10185020901a100"
    "05091901290315002501950375018102"
    "950175058101"
    "05010930093109381581257f750895038106"
    "c0c0"
    # Report IDs 3 to 7, precision touchpad: fingers, then capabilities, certification, and modes.
    "050d0905a1018503 550e65113500"
    + "050d0922a102 15002501094709427501950281022505095175039501810281030501"
      "751009303500264a054656048102 093126490346b2028102 c0" * MAX_FINGERS
    + "050d4500550c66011027ffff0000751095010956810255006500"
    "0954257f75088102 050909012501750181029507 8103"
    "050d850409550959250f75049502b102"
    "0600ff850509c526ff007508960001b102 c0"
    "050d090ea1018506 0922a1020952250a75089501b102c0"
    "0922a100850709570958250175019502b1029506b103c0 c0"
)

# Report IDs 1 to 3, touchscreen: fingers, then capabilities and certification. Report ID 4, pen.
# The ranges are those of the real screen: 16384 x 9600 units, 262.7 x 164.2 mm.
TABLET_MAP = bytes.fromhex(
    "050d0904a1018501 550e65113500"
    + "050d0922a102 094215002501750195018102 0951257f75078102"
      "05017510093026004046430a8102 093126802546 6a068102 c0" * SCREEN_FINGERS
    + "050d4500550c66011027ffff0000751009568102 55006500 0954257f75088102"
    "850209552505b102"
    "0600ff850309c526ff007508960001b102 c0"
    "050d0902a10185040920a100"
    "094209440945093c0932095a 15002501750195068102 95028103"
    "050175109501550e65113500 093026004046430a8102 0931268025466a068102"
    "050d450055006500 093026ff0f8102"
    "093d550e651436d8dc46282316d8dc2628238102 093e8102 c0 c0"
)

PROPS = "org.freedesktop.DBus.Properties"
SERVICE = "org.bluez.GattService1"
CHRC = "org.bluez.GattCharacteristic1"
DESC = "org.bluez.GattDescriptor1"
ADV = "org.bluez.LEAdvertisement1"
AGENT = "org.bluez.Agent1"
ROOT = "/btkbd"
# The "authenticated" flags make the host pair with the 6-digit code before it can use the keyboard.
READ, WRITE, NOTIFY = (f"encrypt-authenticated-{x}" for x in ("read", "write", "notify"))


def report(pressed: set[int]) -> bytes:
    modifiers = sum(1 << i for i, key in enumerate(MODIFIERS) if key in pressed)
    keys = sorted(USAGE[key] for key in pressed if key in USAGE)
    if len(keys) > 6:
        keys = [0x01] * 6  # ErrorRollOver
    return bytes([modifiers, 0] + keys + [0] * (6 - len(keys)))


class Pointer:
    """Turns touchpad frames into mouse reports: buttons, dx, dy, wheel."""

    def __init__(self, res_x: int, res_y: int):
        self.res_x, self.res_y = res_x, res_y
        self.fingers = self.most = self.button = self.sent = self.x = self.y = 0
        self.start = self.travel = self.move_x = self.move_y = self.wheel = 0.0
        self.click = self.clicked = False

    def frame(self, now: float, fingers: int, x: int, y: int, click: bool) -> list[bytes]:
        tap = 0
        if fingers != self.fingers:
            if not self.fingers:
                self.start, self.travel, self.most, self.clicked = now, 0.0, 0, False
            elif (not fingers and not self.clicked
                  and now - self.start < TAP_SECONDS and self.travel < TAP_MM):
                tap = 2 if self.most >= 2 else 1
            # The position follows a different finger, so it jumps.
            self.fingers, self.x, self.y = fingers, x, y
        self.most = max(self.most, fingers)
        dx, dy = (x - self.x) / self.res_x, (y - self.y) / self.res_y
        self.x, self.y = x, y
        self.travel += abs(dx) + abs(dy)
        if click != self.click:
            self.click = click
            self.button = (2 if fingers >= 2 else 1) if click else 0
            self.clicked = self.clicked or click
        if self.button or fingers == 1:
            self.move_x += dx * POINTER_SPEED
            self.move_y += dy * POINTER_SPEED
        elif fingers == 2:
            self.wheel += dy / SCROLL_MM * (1 if NATURAL_SCROLL else -1)
        steps = [max(-127, min(127, int(v))) for v in (self.move_x, self.move_y, self.wheel)]
        self.move_x, self.move_y, self.wheel = (
            self.move_x - steps[0], self.move_y - steps[1], self.wheel - steps[2])
        reports = []
        if any(steps) or self.button != self.sent:
            self.sent = self.button
            reports.append(bytes([self.button] + [step & 0xFF for step in steps]))
        if tap:
            reports += [bytes([tap, 0, 0, 0]), bytes(4)]
        return reports


def find_devices(names: list[str], root: str = "/sys/class/input") -> list[str]:
    paths = {}
    for event in glob.glob(f"{root}/event*"):
        with open(f"{event}/device/name") as file:
            paths[file.read().rstrip("\n")] = f"/dev/input/{os.path.basename(event)}"
    for name in names:
        if name not in paths:
            sys.exit(f"Input device not found: {name}")
    return [paths[name] for name in names]


def open_devices(names: list[str]) -> list[evdev.InputDevice]:
    """Gives this user access only while the devices open; an open device stays usable."""
    paths, user = find_devices(names), f"u:{os.getuid()}"
    if subprocess.run(["sudo", "-p", SUDO_PROMPT, "-v"]).returncode:
        sys.exit("Cannot open the input devices without sudo.")
    setfacl = ["sudo", "-p", SUDO_PROMPT, "setfacl"]
    # A signal between the grant and the revoke would leave the access in place.
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
    try:
        if subprocess.run([*setfacl, "-m", f"{user}:rw", *paths]).returncode:
            sys.exit("Cannot get access to the input devices.")
        return [evdev.InputDevice(path) for path in paths]
    finally:
        if subprocess.run([*setfacl, "-x", user, *paths]).returncode:
            print("Warning: your user can still read the input devices. Restart the laptop to undo this.")
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def uuid16(short: str) -> str:
    return f"0000{short}-0000-1000-8000-00805f9b34fb"


def strings(items: list[str]) -> dbus.Array:
    return dbus.Array(items, signature="s")


def battery_level() -> bytes:
    paths = glob.glob("/sys/class/power_supply/BAT*/capacity")
    return bytes([int(open(paths[0]).read())]) if paths else b"\x64"


class Node(dbus.service.Object):
    def __init__(self, bus, path, iface, props):
        super().__init__(bus, path)
        self.path, self.iface, self.props = dbus.ObjectPath(path), iface, props

    @dbus.service.method(PROPS, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return self.props


class Characteristic(Node):
    host = None  # path of the device that uses the keyboard
    receiver = "org.bluez"

    def __init__(self, bus, service, name, uuid, flags, value=b"",
                 on_notify=lambda on: None, on_write=lambda value: None):
        props = {"Service": service.path, "UUID": uuid16(uuid), "Flags": strings(flags)}
        super().__init__(bus, f"{service.path}/{name}", CHRC, props)
        self.value, self.on_notify, self.on_write = value, on_notify, on_write
        self.paired_only = READ in flags

    @dbus.service.method(CHRC, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        if self.paired_only:
            Characteristic.host = options.get("device", self.host)
        return dbus.Array(self.value[int(options.get("offset", 0)):], signature="y")

    @dbus.service.method(CHRC, in_signature="aya{sv}")
    def WriteValue(self, value, options):
        Characteristic.host = options.get("device", self.host)
        self.on_write(bytes(value))

    @dbus.service.method(CHRC)
    def StartNotify(self):
        self.on_notify(True)

    @dbus.service.method(CHRC)
    def StopNotify(self):
        self.on_notify(False)

    def notify(self, value: bytes) -> None:
        self.value = value
        # Addressed to BlueZ only: any program can read a broadcast, and this one carries keystrokes.
        message = dbus.lowlevel.SignalMessage(self.path, PROPS, "PropertiesChanged")
        message.append(CHRC, {"Value": dbus.Array(value, signature="y")}, [], signature="sa{sv}as")
        message.set_destination(self.receiver)
        self.connection.send_message(message)


class ReportReference(Node):
    def __init__(self, bus, chrc, value):
        props = {"Characteristic": chrc.path, "UUID": uuid16("2908"), "Flags": strings(["read"])}
        super().__init__(bus, f"{chrc.path}/ref", DESC, props)
        self.value = value

    @dbus.service.method(DESC, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        return dbus.Array(self.value, signature="y")


class Advertisement(Node):
    @dbus.service.method(ADV)
    def Release(self):
        pass


class Application(dbus.service.Object):
    def __init__(self, bus, nodes):
        super().__init__(bus, ROOT)
        self.nodes = nodes

    @dbus.service.method("org.freedesktop.DBus.ObjectManager", out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {node.path: {node.iface: node.props} for node in self.nodes}


class Terminal:
    """Gives each line typed in the terminal to the newest open question."""

    def __init__(self):
        self.questions = {}
        if sys.stdin.isatty():
            GLib.io_add_watch(sys.stdin, GLib.IO_IN, self.on_line)

    def ask(self, topic, text, answer) -> None:
        self.questions.pop(topic, None)
        self.questions[topic] = answer
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
        print(text, end="", flush=True)

    def cancel(self, topic) -> None:
        self.questions.pop(topic, None)

    def on_line(self, *_) -> bool:
        line = sys.stdin.readline()
        if line and self.questions:
            self.questions.popitem()[1](line)
        return bool(line)


class Agent(dbus.service.Object):
    def __init__(self, bus, path, terminal):
        super().__init__(bus, path)
        self.terminal = terminal

    @dbus.service.method(AGENT, in_signature="o", out_signature="u", async_callbacks=("ok", "err"))
    def RequestPasskey(self, device, ok, err):
        def answer(line):
            try:
                ok(dbus.UInt32(int(line)))
            except (ValueError, OverflowError):
                err(dbus.DBusException("not a number", name="org.bluez.Error.Rejected"))

        self.terminal.ask("code", "Type the 6-digit code that the host shows, then press Enter: ", answer)

    @dbus.service.method(AGENT, in_signature="os")
    def AuthorizeService(self, device, uuid):
        if uuid.lower() not in (uuid16("1812"), uuid16("180f")):
            raise dbus.DBusException("not offered here", name="org.bluez.Error.Rejected")

    @dbus.service.method(AGENT)
    def Cancel(self):
        self.terminal.cancel("code")

    @dbus.service.method(AGENT)
    def Release(self):
        pass


class Contacts:
    """Keeps the state of each finger from multitouch events."""

    def __init__(self, slot: int):
        self.slot = slot
        self.axes = [{e.ABS_MT_POSITION_X: 0, e.ABS_MT_POSITION_Y: 0, e.ABS_MT_TOOL_TYPE: 0} for _ in range(10)]
        self.down: set[int] = set()
        self.lifted: set[int] = set()

    def event(self, code: int, value: int) -> None:
        if code == e.ABS_MT_SLOT:
            self.slot = value
        elif code == e.ABS_MT_TRACKING_ID:
            (self.down.add if value >= 0 else self.down.discard)(self.slot)
            (self.lifted.discard if value >= 0 else self.lifted.add)(self.slot)
        elif code in self.axes[self.slot]:
            self.axes[self.slot][code] = value


class Touchpad(Contacts):
    """Makes precision-touchpad reports."""

    click = False

    def frame(self, now: float, click: bool) -> bytes | None:
        slots = sorted(self.down | self.lifted)[:MAX_FINGERS]
        if not slots and click == self.click:
            return None
        self.click = click
        fingers = b""
        for slot in slots:
            x, y, tool = self.axes[slot].values()
            flags = (tool != MT_TOOL_PALM) | (slot in self.down) << 1 | slot << 2
            fingers += struct.pack("<BHH", flags, x, y)
        self.lifted.clear()
        return fingers.ljust(5 * MAX_FINGERS, b"\0") + struct.pack(
            "<HBB", round(now * 10000) & 0xFFFF, len(slots), click)


class Touchscreen(Contacts):
    """Makes touchscreen reports without palms."""

    def __init__(self, slot: int):
        super().__init__(slot)
        self.shown: set[int] = set()
        self.palms: set[int] = set()

    def frame(self, now: float) -> bytes | None:
        self.palms = {slot for slot in self.down
                      if slot in self.palms or self.axes[slot][e.ABS_MT_TOOL_TYPE] == MT_TOOL_PALM}
        gone = self.shown - self.down | self.shown & self.palms
        fresh = sorted(self.down - self.palms - self.shown)[:SCREEN_FINGERS - len(self.shown)]
        self.shown = self.shown - gone | set(fresh)
        self.lifted.clear()
        slots = sorted(gone | self.shown)
        if not slots:
            return None
        fingers = b"".join(struct.pack("<BHH", (slot in self.shown) | slot << 1,
                                       self.axes[slot][e.ABS_MT_POSITION_X], self.axes[slot][e.ABS_MT_POSITION_Y])
                           for slot in slots)
        return fingers.ljust(5 * SCREEN_FINGERS, b"\0") + struct.pack("<HB", round(now * 10000) & 0xFFFF, len(slots))


class Pen:
    """Makes pen reports: buttons, position, pressure, and tilt."""

    def __init__(self):
        self.keys: set[int] = set()
        self.axes = {axis: 0 for axis in (e.ABS_X, e.ABS_Y, e.ABS_PRESSURE, e.ABS_TILT_X, e.ABS_TILT_Y)}

    def event(self, kind: int, code: int, value: int) -> None:
        if kind == e.EV_KEY:
            (self.keys.add if value else self.keys.discard)(code)
        elif kind == e.EV_ABS and code in self.axes:
            self.axes[code] = value

    def report(self) -> bytes:
        rubber, touching = e.BTN_TOOL_RUBBER in self.keys, e.BTN_TOUCH in self.keys
        flags = ((touching and not rubber), e.BTN_STYLUS in self.keys, (touching and rubber),
                 rubber, rubber or e.BTN_TOOL_PEN in self.keys, e.BTN_STYLUS2 in self.keys)
        return struct.pack("<BHHHhh", sum(on << i for i, on in enumerate(flags)), *self.axes.values())


class Away:
    """Keeps the panel dark and the laptop awake; Hyprland sees no input and would suspend it."""

    def __init__(self, bus):
        self.logind = dbus.Interface(
            bus.get_object("org.freedesktop.login1", "/org/freedesktop/login1"),
            "org.freedesktop.login1.Manager")
        self.inhibitor = -1

    def __call__(self, on: bool) -> None:
        if on:
            try:
                self.inhibitor = self.logind.Inhibit(
                    "sleep", "bluetooth_input", "Keyboard in use by another device", "block").take()
            except dbus.DBusException as error:
                print(f"Warning: the laptop can suspend during use: {error}")
        elif self.inhibitor >= 0:
            os.close(self.inhibitor)
            self.inhibitor = -1
        action = "off" if on else "on"
        try:
            subprocess.run(
                ["hyprctl", "dispatch", f'hl.dsp.dpms({{ action = "{action}", monitor = "{PANEL}" }})'],
                stdout=subprocess.DEVNULL, timeout=2)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"Warning: cannot turn the screen {action}: {error}")


class Bridge:
    """Forwards the local input devices to a host that the user confirmed."""

    def __init__(self, dev, pad, screens, loop, away, confirm):
        self.dev, self.pad, self.loop, self.away, self.confirm = dev, pad, loop, away, confirm
        self.confirmed = None
        self.devices = [dev, pad, *screens]
        self.screen, self.stylus, _ = screens
        self.touchscreen, self.pen = Touchscreen(self.screen.absinfo(e.ABS_MT_SLOT).value), Pen()
        self.finger_input = self.pen_input = None
        self.pen_next, self.pen_flags, self.pen_time, self.pen_timer = None, 0, 0.0, False
        self.mode = "k"
        self.input = self.mouse = self.touch = self.pointer = None
        self.touchpad = Touchpad(pad.absinfo(e.ABS_MT_SLOT).value)
        self.touch_mode = False
        self.pressed: set[int] = set()
        self.pad_keys: set[int] = set()
        self.pad_pos = {axis: pad.absinfo(axis).value for axis in (e.ABS_X, e.ABS_Y)}
        self.connected = self.wanted = self.grabbed = self.quitting = False
        self.host_caps = self.local_caps = False

    def set_connected(self, on: bool) -> None:
        self.connected = on
        if not on:
            self.wanted = self.touch_mode = self.host_caps = False
            print("\nHost disconnected. The keyboard is local.")
            self.sync_grab()
        elif self.confirmed and self.confirmed == Characteristic.host:
            self.start()
        else:
            host = Characteristic.host
            self.confirm(lambda answer: self.accept(host, answer))

    def accept(self, host: str | None, answer: str) -> None:
        if self.connected and host != Characteristic.host:
            self.set_connected(True)
        elif self.connected:
            mode = answer.strip().lower() or "k"
            if mode not in MODES:
                return self.confirm(lambda answer: self.accept(host, answer))
            self.confirmed, self.mode = host, mode
            self.start()

    def start(self) -> None:
        self.wanted = True
        self.sync_grab()

    def set_touch_mode(self, value: bytes) -> None:
        self.touch_mode = value[:1] == b"\x03"

    def set_leds(self, value: bytes) -> None:
        self.host_caps = bool(value and value[0] & 2)
        if self.grabbed:
            self.dev.set_led(e.LED_CAPSL, self.host_caps)

    def sync_grab(self) -> None:
        # A grab while a key is down hides the release from the desktop, and the key repeats there.
        if self.wanted and not self.grabbed and not self.pressed:
            for device in self.devices:
                device.grab()
            self.pointer = Pointer(*(self.pad.absinfo(axis).resolution or 12 for axis in self.pad_pos))
            self.grabbed = True
            self.local_caps = e.LED_CAPSL in self.dev.leds()
            self.dev.set_led(e.LED_CAPSL, self.host_caps)
            print(f"In use by the host: {MODES[self.mode]}. To stop, press both Ctrl keys.")
            self.away(True)
        elif self.grabbed and not self.wanted:
            self.dev.set_led(e.LED_CAPSL, self.local_caps)
            for device in self.devices:
                device.ungrab()
            self.grabbed = False
            self.away(False)

    def on_keys(self, *_) -> bool:
        for event in self.dev.read():
            if event.type != e.EV_KEY or event.value == 2:
                continue
            (self.pressed.add if event.value else self.pressed.discard)(event.code)
            if self.quitting or not self.grabbed:
                continue
            self.quitting = EXIT_CHORD <= self.pressed
            if self.mode != "p":
                self.input.notify(report(set() if self.quitting else self.pressed))
                if self.quitting:
                    self.mouse.notify(bytes(4))
        if self.quitting and not self.pressed:
            self.loop.quit()
        self.sync_grab()
        return True

    def on_touch(self, *_) -> bool:
        for event in self.pad.read():
            if event.type == e.EV_KEY:
                (self.pad_keys.add if event.value else self.pad_keys.discard)(event.code)
            elif event.type == e.EV_ABS and event.code in self.pad_pos:
                self.pad_pos[event.code] = event.value
            elif event.type == e.EV_ABS:
                self.touchpad.event(event.code, event.value)
            elif event.type == e.EV_SYN:
                touch_report = self.touchpad.frame(event.timestamp(), e.BTN_LEFT in self.pad_keys)
                if not self.grabbed or self.quitting or self.mode == "p":
                    continue
                if self.touch_mode:
                    if touch_report:
                        self.touch.notify(touch_report)
                    continue
                fingers = max((n for code, n in FINGERS.items() if code in self.pad_keys), default=0)
                for mouse_report in self.pointer.frame(
                        event.timestamp(), fingers, self.pad_pos[e.ABS_X], self.pad_pos[e.ABS_Y],
                        e.BTN_LEFT in self.pad_keys):
                    self.mouse.notify(mouse_report)
        return True

    @property
    def tablet_active(self) -> bool:
        return self.mode != "k" and self.grabbed and not self.quitting

    def on_screen(self, *_) -> bool:
        for event in self.screen.read():
            if event.type == e.EV_ABS:
                self.touchscreen.event(event.code, event.value)
            elif event.type == e.EV_SYN:
                finger_report = self.touchscreen.frame(event.timestamp())
                if finger_report and self.tablet_active:
                    self.finger_input.notify(finger_report)
        return True

    def on_pen(self, *_) -> bool:
        for event in self.stylus.read():
            self.pen.event(event.type, event.code, event.value)
            if event.type == e.EV_SYN:
                self.queue_pen(event.timestamp())
        return True

    def queue_pen(self, now: float) -> None:
        self.pen_next = self.pen.report()
        if self.pen_next[0] != self.pen_flags or now - self.pen_time >= PEN_INTERVAL:
            self.pen_flags, self.pen_time = self.pen_next[0], now
            self.send_pen()
        elif not self.pen_timer:
            self.pen_timer = True
            GLib.timeout_add(round(PEN_INTERVAL * 1000), self.on_pen_timer)

    def on_pen_timer(self) -> bool:
        self.pen_timer = False
        self.send_pen()
        return False

    def send_pen(self) -> None:
        if self.pen_next and self.tablet_active:
            self.pen_input.notify(self.pen_next)
        self.pen_next = None


def hid_service(bus, name: str, report_map: bytes, reports) -> tuple[list[Node], dict[str, Characteristic]]:
    """Takes (name, report ID, type, flags, value, callbacks) for each report."""
    service = Node(bus, f"{ROOT}/{name}", SERVICE, {"UUID": uuid16("1812"), "Primary": dbus.Boolean(True)})
    chrcs = {report[0]: Characteristic(bus, service, report[0], "2a4d", report[3], report[4], **report[5])
             for report in reports}
    return [
        service, *chrcs.values(),
        *(ReportReference(bus, chrcs[report[0]], bytes(report[1:3])) for report in reports),
        Characteristic(bus, service, "info", "2a4a", [READ], b"\x11\x01\x00\x02"),
        Characteristic(bus, service, "map", "2a4b", [READ], report_map),
        Characteristic(bus, service, "control", "2a4c", [WRITE, "write-without-response"]),
        Characteristic(bus, service, "protocol", "2a4e", [READ, WRITE, "write-without-response"], b"\x01"),
    ], chrcs


def conn_interval(name: str, value: int | None = None) -> int:
    path = f"/sys/kernel/debug/bluetooth/{os.path.basename(ADAPTER)}/conn_{name}_interval"
    command = ["cat", path] if value is None else ["tee", path]
    return int(subprocess.run(["sudo", "-n", *command], input=None if value is None else str(value),
                              capture_output=True, text=True, check=True).stdout)


def set_link_interval(low: int, high: int) -> None:
    # The kernel refuses a minimum above the maximum, so the lowest legal minimum goes first.
    for name, value in (("min", 6), ("max", high), ("min", low)):
        conn_interval(name, value)


def main() -> None:
    lock = open(__file__)  # held until exit; a second copy would fight for the keyboard
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("bluetooth_input is already running.")
    dev, pad, *screens = open_devices(
        [KEYBOARD, TOUCHPAD, *(TOUCHSCREEN + suffix for suffix in ("", " Stylus", " Mouse"))])

    # The EC turns the keyboard off in tablet mode unless it is held in laptop mode.
    tablet_mode = ["sudo", "-p", SUDO_PROMPT, "framework_tool", "--tablet-mode"]
    fold = sys.stdin.isatty() and subprocess.run(tablet_mode + ["laptop"]).returncode == 0
    if not fold:
        print("Warning: the keyboard will turn off when the laptop is folded.")

    old_interval = None
    if fold:
        try:
            old_interval = conn_interval("min"), conn_interval("max")
            set_link_interval(*LINK_INTERVAL)
        except (subprocess.CalledProcessError, ValueError) as error:
            print(f"Warning: cannot speed up the Bluetooth link: {error}")

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    loop = GLib.MainLoop()
    terminal = Terminal()

    def confirm(accept) -> None:
        if not sys.stdin.isatty():
            return accept("")
        try:
            name = bus.get_object("org.bluez", Characteristic.host).Get(
                "org.bluez.Device1", "Alias", dbus_interface=PROPS)
        except (dbus.DBusException, TypeError):
            name = "A host"
        choices = "".join(f"  {key}  {text}\n" for key, text in MODES.items())
        terminal.ask("confirm", f"\n{name} is connected. To stop, press both Ctrl keys.\n\n{choices}\nMode [K/t/p]: ", accept)

    bridge = Bridge(dev, pad, screens, loop, Away(bus), confirm)
    errors: list[str] = []

    INPUT, OUTPUT, FEATURE = 1, 2, 3
    keyboard_nodes, keyboard = hid_service(bus, "hid", REPORT_MAP, [
        ("input", 1, INPUT, [READ, NOTIFY], bytes(8), {"on_notify": bridge.set_connected}),
        ("mouse", 2, INPUT, [READ, NOTIFY], bytes(4), {}),
        ("touch", 3, INPUT, [READ, NOTIFY], bytes(5 * MAX_FINGERS + 4), {}),
        ("leds", 1, OUTPUT, [READ, WRITE, "write-without-response"], b"\x00", {"on_write": bridge.set_leds}),
        ("capabilities", 4, FEATURE, [READ, WRITE], bytes([MAX_FINGERS]), {}),
        ("certification", 5, FEATURE, [READ, WRITE], bytes(256), {}),
        ("mode", 6, FEATURE, [READ, WRITE], b"\x00", {"on_write": bridge.set_touch_mode}),
        ("switches", 7, FEATURE, [READ, WRITE], b"\x03", {}),
    ])
    tablet_nodes, tablet = hid_service(bus, "tablet", TABLET_MAP, [
        ("fingers", 1, INPUT, [READ, NOTIFY], bytes(5 * SCREEN_FINGERS + 3), {}),
        ("capabilities", 2, FEATURE, [READ, WRITE], bytes([SCREEN_FINGERS]), {}),
        ("certification", 3, FEATURE, [READ, WRITE], bytes(256), {}),
        ("pen", 4, INPUT, [READ, NOTIFY], bytes(11), {}),
    ])
    bridge.input, bridge.mouse, bridge.touch = keyboard["input"], keyboard["mouse"], keyboard["touch"]
    bridge.finger_input, bridge.pen_input = tablet["fingers"], tablet["pen"]
    bat = Node(bus, f"{ROOT}/bat", SERVICE, {"UUID": uuid16("180f"), "Primary": dbus.Boolean(True)})
    battery = Characteristic(bus, bat, "level", "2a19", ["read"], battery_level())
    app = Application(bus, [*keyboard_nodes, *tablet_nodes, bat, battery])
    bluez = bus.get_object("org.bluez", "/org/bluez")
    adapter = bus.get_object("org.bluez", ADAPTER)
    adapter_props = dbus.Interface(adapter, PROPS)
    alias = adapter_props.Get("org.bluez.Adapter1", "Alias")
    advert = Advertisement(bus, f"{ROOT}/advert", ADV, {
        "Type": "peripheral",
        "ServiceUUIDs": strings([uuid16("1812")]),
        "Appearance": dbus.UInt16(0x03C1),
        "LocalName": alias,
        "Discoverable": dbus.Boolean(True),
    })
    agent = Agent(bus, f"{ROOT}/agent", terminal)

    def on_device(iface, changed, invalidated, path) -> None:
        if changed.get("Connected") and not bridge.connected:
            Characteristic.host = path

    bus.add_signal_receiver(on_device, "PropertiesChanged", PROPS, "org.bluez",
                            arg0="org.bluez.Device1", path_keyword="path")

    def fail(error: dbus.DBusException) -> None:
        errors.append(str(error))
        loop.quit()

    agents = dbus.Interface(bluez, "org.bluez.AgentManager1")
    gatt = dbus.Interface(adapter, "org.bluez.GattManager1")
    adverts = dbus.Interface(adapter, "org.bluez.LEAdvertisingManager1")
    was_pairable = adapter_props.Get("org.bluez.Adapter1", "Pairable")
    try:
        adapter_props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
        agents.RegisterAgent(agent, "KeyboardOnly")
        agents.RequestDefaultAgent(agent)
        # BlueZ calls back into this process, so these two must not block.
        gatt.RegisterApplication(
            app, {}, reply_handler=lambda: None, error_handler=fail)
        adverts.RegisterAdvertisement(
            advert, {}, reply_handler=lambda: None, error_handler=fail)

        def tick() -> bool:
            battery.value = battery_level()
            if fold:
                subprocess.run(["sudo", "-n", "-v"], stderr=subprocess.DEVNULL)
            return True

        GLib.timeout_add_seconds(60, tick)
        GLib.io_add_watch(dev.fd, GLib.IO_IN, bridge.on_keys)
        GLib.io_add_watch(pad.fd, GLib.IO_IN, bridge.on_touch)
        GLib.io_add_watch(bridge.screen.fd, GLib.IO_IN, bridge.on_screen)
        GLib.io_add_watch(bridge.stylus.fd, GLib.IO_IN, bridge.on_pen)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, loop.quit)
        print(f'Ready. On the host, open the Bluetooth settings and select "{alias}".')
        loop.run()
    finally:
        try:
            in_use, bridge.wanted = bridge.connected, False
            bridge.sync_grab()
            # bluetoothd 5.88 crashes if the services go away while the host disconnects, and it
            # turns Pairable on when they go away, so the order matters.
            for unregister, node in ((gatt.UnregisterApplication, app),
                                     (adverts.UnregisterAdvertisement, advert),
                                     (agents.UnregisterAgent, agent)):
                try:
                    unregister(node)
                except dbus.DBusException:
                    pass  # it was not registered
            if in_use and Characteristic.host:
                try:
                    bus.get_object("org.bluez", Characteristic.host).Disconnect(
                        dbus_interface="org.bluez.Device1", timeout=5)
                except dbus.DBusException as error:
                    print(f"Warning: cannot disconnect the host: {error}")
            adapter_props.Set("org.bluez.Adapter1", "Pairable", was_pairable)
        finally:
            if fold:
                subprocess.run(tablet_mode + ["auto"])
            if old_interval:
                set_link_interval(*old_interval)
    if errors:
        sys.exit("BlueZ refused the keyboard: " + "; ".join(errors))


def self_test() -> None:
    with tempfile.TemporaryDirectory() as root:
        for event, name in (("event3", "Pen Stylus"), ("event12", "Pen")):
            os.makedirs(f"{root}/{event}/device")
            with open(f"{root}/{event}/device/name", "w") as file:
                file.write(name + "\n")
        assert find_devices(["Pen", "Pen Stylus"], root) == ["/dev/input/event12", "/dev/input/event3"]
        try:
            find_devices(["Pen", "Mouse"], root)
        except SystemExit:
            pass
        else:
            raise AssertionError("a missing device stops the script")
    calls = []
    def fake_run(command, **_):
        calls.append(command)
        return SimpleNamespace(returncode=int("-m" in command))
    with mock.patch("subprocess.run", fake_run), mock.patch(f"{__name__}.find_devices", lambda names: ["/dev/null"]):
        try:
            open_devices(["Pen"])
        except SystemExit:
            pass
    assert "-x" in calls[-1], "a failed grant is still revoked"
    assert report(set()) == bytes(8)
    assert report({e.KEY_LEFTSHIFT, e.KEY_A}) == bytes([0x02, 0, 0x04, 0, 0, 0, 0, 0])
    assert report({e.KEY_RIGHTMETA})[0] == 0x80
    assert report({e.KEY_MUTE}) == bytes(8)
    for key, usage in [(e.KEY_0, 0x27), (e.KEY_F12, 0x45), (e.KEY_UP, 0x52), (e.KEY_COMPOSE, 0x65)]:
        assert report({key})[2] == usage, hex(usage)
    seven = {e.KEY_A, e.KEY_B, e.KEY_C, e.KEY_D, e.KEY_E, e.KEY_F, e.KEY_G, e.KEY_LEFTCTRL}
    assert report(seven) == bytes([0x01, 0] + [0x01] * 6)
    pointer = Pointer(10, 10)
    assert pointer.frame(0.0, 1, 100, 100, False) == []
    assert pointer.frame(0.5, 1, 110, 90, False) == [bytes([0, POINTER_SPEED, 256 - POINTER_SPEED, 0])]
    assert pointer.frame(0.6, 0, 110, 90, False) == [], "a slow touch is not a tap"
    pointer.frame(1.0, 1, 500, 500, False)
    assert pointer.frame(1.05, 0, 500, 500, False) == [bytes([1, 0, 0, 0]), bytes(4)], "tap"
    pointer.frame(2.0, 2, 300, 300, False)
    wheel = pointer.frame(2.5, 2, 300, 300 + 10 * SCROLL_MM, False)
    assert wheel == [bytes([0, 0, 0, 1 if NATURAL_SCROLL else 255])], wheel
    pointer.frame(2.6, 0, 300, 300, False)
    assert pointer.frame(3.0, 2, 300, 300, True) == [bytes([2, 0, 0, 0])], "two-finger click"
    assert pointer.frame(3.02, 2, 310, 300, True) == [bytes([2, POINTER_SPEED, 0, 0])], "drag"
    assert pointer.frame(3.04, 2, 310, 300, False) == [bytes(4)]
    assert pointer.frame(3.06, 0, 310, 300, False) == [], "a click is not also a tap"
    log = []
    lit = {e.LED_CAPSL}
    def fake(name):
        return SimpleNamespace(grab=lambda: log.append(name), ungrab=lambda: log.append("-" + name),
                               leds=lambda: list(lit),
                               set_led=lambda led, on: (lit.add if on else lit.discard)(led),
                               absinfo=lambda axis: SimpleNamespace(value=0, resolution=12))
    accepts = []
    screens = [fake("screen"), fake("pen"), fake("mouse")]
    bridge = Bridge(fake("keys"), fake("pad"), screens, None, lambda on: log.append(on), accepts.append)
    Characteristic.host = "/a"
    bridge.set_connected(True)
    assert log == [] and len(accepts) == 1, "a new host needs a confirmation"
    bridge.set_connected(False)
    accepts.pop()("")
    assert not bridge.wanted, "a late confirmation does nothing"
    bridge.set_connected(True)
    bridge.pressed = {e.KEY_ENTER}
    accepts.pop()("x\n")
    assert not bridge.wanted and len(accepts) == 1, "an unknown answer asks again"
    accepts.pop()("T\n")
    assert bridge.mode == "t"
    assert log == [], "no takeover while a key is down"
    bridge.pressed = set()
    bridge.set_leds(b"\x00")
    assert lit, "the light is local until the takeover"
    bridge.sync_grab()
    bridge.sync_grab()
    assert log == ["keys", "pad", "screen", "pen", "mouse", True]
    assert not lit, "the takeover shows the state of the host"
    bridge.set_leds(b"\x02")
    assert lit == {e.LED_CAPSL}
    bridge.set_leds(b"\x01")
    assert not lit, "Num Lock is not Caps Lock"
    bridge.set_leds(b"")
    log.clear()
    bridge.set_connected(False)
    assert lit, "the local light comes back"
    bridge.sync_grab()
    assert log == ["-keys", "-pad", "-screen", "-pen", "-mouse", False], "input returns before the slower steps"
    bridge.set_connected(True)
    assert bridge.wanted and bridge.mode == "t" and not accepts, "the same host can come back without a confirmation"
    bridge.set_connected(False)
    Characteristic.host = "/b"
    bridge.set_connected(True)
    assert not bridge.wanted and len(accepts) == 1, "another host needs its own confirmation"
    assert len(REPORT_MAP) <= 512, "the longest value that Bluetooth LE can carry"
    pad = Touchpad(0)
    def touch(*events):
        for code, value in events:
            pad.event(code, value)
    idle = bytes(5 * (MAX_FINGERS - 1))
    assert pad.frame(0.0, False) is None
    touch((e.ABS_MT_TRACKING_ID, 7), (e.ABS_MT_POSITION_X, 258), (e.ABS_MT_POSITION_Y, 3))
    assert pad.frame(0.001, False) == bytes([3, 2, 1, 3, 0]) + idle + bytes([10, 0, 1, 0])
    touch((e.ABS_MT_SLOT, 1), (e.ABS_MT_TRACKING_ID, 8), (e.ABS_MT_TOOL_TYPE, 2))
    two = pad.frame(0.002, True)
    assert (two[0], two[5], two[-2], two[-1]) == (3, 4 | 2, 2, 1), "second finger is a palm, button down"
    touch((e.ABS_MT_TRACKING_ID, -1), (e.ABS_MT_SLOT, 0), (e.ABS_MT_TRACKING_ID, -1))
    up = pad.frame(0.003, False)
    assert (up[:5], up[-2]) == (bytes([1, 2, 1, 3, 0]), 2), "lifted fingers are reported once"
    assert pad.frame(0.004, False) is None
    touch((e.ABS_MT_TRACKING_ID, 9))
    assert pad.frame(0.005, False)[:5] == bytes([3, 2, 1, 3, 0]), "the kernel omits an unchanged position"
    Characteristic.host = "/c"
    accepts.pop()("\n")
    assert not bridge.wanted and len(accepts) == 1, "the answer was for the host that was named"
    accepts.pop()("\n")
    assert bridge.wanted and bridge.mode == "k" and bridge.confirmed == "/c"

    for mode in "ktp":
        sent, stops = [], []
        def key_events(*events):
            return lambda: [SimpleNamespace(type=kind, code=code, value=value, timestamp=lambda: 1.0)
                            for kind, code, value in events]
        bridge.mode, bridge.quitting, bridge.touch_mode, bridge.pressed = mode, False, True, set()
        bridge.loop = SimpleNamespace(quit=lambda: stops.append(True))
        for name in ("input", "mouse", "touch", "finger_input", "pen_input"):
            setattr(bridge, name, SimpleNamespace(notify=lambda value, name=name: sent.append(name)))
        bridge.dev.read = key_events((e.EV_KEY, e.KEY_A, 1), (e.EV_KEY, e.KEY_A, 0))
        bridge.on_keys()
        bridge.pad.read = key_events((e.EV_KEY, e.BTN_LEFT, mode != "t"), (e.EV_SYN, 0, 0))
        bridge.on_touch()
        bridge.screen.read = key_events((e.EV_ABS, e.ABS_MT_TRACKING_ID, 1), (e.EV_SYN, 0, 0))
        bridge.on_screen()
        bridge.screen.read = key_events((e.EV_ABS, e.ABS_MT_TRACKING_ID, -1), (e.EV_SYN, 0, 0))
        bridge.on_screen()
        assert ("input" in sent, "touch" in sent, "finger_input" in sent) == (
            mode != "p", mode != "p", mode != "k"), (mode, sent)
        bridge.dev.read = key_events(*((e.EV_KEY, code, value) for value in (1, 0) for code in EXIT_CHORD))
        bridge.on_keys()
        assert stops, f"both Ctrl keys stop mode {mode}"
        assert mode != "p" or not {"input", "mouse", "touch"} & set(sent)

    assert len(TABLET_MAP) <= 512
    screen = Touchscreen(0)
    def finger(slot, *events):
        for code, value in ((e.ABS_MT_SLOT, slot), *events):
            screen.event(code, value)
    start, lift = (e.ABS_MT_TRACKING_ID, 1), (e.ABS_MT_TRACKING_ID, -1)
    finger(2, start, (e.ABS_MT_POSITION_X, 258), (e.ABS_MT_POSITION_Y, 3))
    first = screen.frame(10.0)
    assert first[:5] == bytes([1 | 2 << 1, 2, 1, 3, 0]) and first[-1] == 1 and len(first) == 5 * SCREEN_FINGERS + 3
    finger(0, start, (e.ABS_MT_TOOL_TYPE, MT_TOOL_PALM))
    assert screen.frame(10.1)[-1] == 1, "a palm is not sent"
    finger(2, (e.ABS_MT_TOOL_TYPE, MT_TOOL_PALM))
    gone = screen.frame(10.2)
    assert (gone[0], gone[-1]) == (2 << 1, 1), "a finger that becomes a palm is lifted"
    finger(2, (e.ABS_MT_TOOL_TYPE, 0))
    assert screen.frame(10.3) is None, "a palm stays a palm until it lifts"
    finger(2, lift)
    screen.frame(10.4)
    finger(2, start)
    assert screen.frame(10.5)[0] == 1 | 2 << 1
    for slot in range(3, 10):
        finger(slot, start)
    assert screen.frame(20.0)[-1] == SCREEN_FINGERS, "extra fingers are left out"

    pen = Pen()
    def draw(*events):
        for kind, code, value in events:
            pen.event(kind, code, value)
        return pen.report()
    assert draw((e.EV_KEY, e.BTN_TOOL_PEN, 1), (e.EV_ABS, e.ABS_X, 258), (e.EV_ABS, e.ABS_Y, 3)) == (
        bytes([0x10, 2, 1, 3, 0]) + bytes(6)), "hover"
    assert draw((e.EV_KEY, e.BTN_TOUCH, 1), (e.EV_ABS, e.ABS_PRESSURE, 4095), (e.EV_ABS, e.ABS_TILT_X, -2),
                (e.EV_KEY, e.BTN_STYLUS, 1)) == bytes([0x13, 2, 1, 3, 0, 0xFF, 0x0F, 0xFE, 0xFF, 0, 0])
    assert draw((e.EV_KEY, e.BTN_TOOL_PEN, 0), (e.EV_KEY, e.BTN_STYLUS, 0), (e.EV_KEY, e.BTN_TOUCH, 0))[0] == 0
    assert draw((e.EV_KEY, e.BTN_TOOL_RUBBER, 1))[0] == 0x18, "eraser hovers"
    assert draw((e.EV_KEY, e.BTN_TOUCH, 1))[0] == 0x1C, "eraser touches"
    print("self-test passed")


if __name__ == "__main__":
    self_test() if "--self-test" in sys.argv else main()
