# framework-12

Tools for the Framework Laptop 12 on Linux.

## palm-filter

Makes the touchscreen ignore large touches, such as a palm. It is a small HID-BPF filter: the kernel
loads it for this touchscreen and marks each touch above a size limit as a palm. The desktop then
ignores that touch.

Needs a kernel with HID-BPF, and `udev-hid-bpf`, `clang`, `llvm`, `libbpf`, `git`, `gcc`, and
`python-evdev`. On Arch:

```
sudo pacman -S --needed udev-hid-bpf clang llvm libbpf git gcc python-evdev
```

`calibrate.py` also needs your user in the `input` group.

| Command (in `palm-filter/`) | What it does |
|---|---|
| `./palm-filter.sh try` | Loads the filter until the next restart |
| `./palm-filter.sh install` | Loads it now and at every start |
| `./palm-filter.sh remove` | Unloads and uninstalls it |
| `./calibrate.py` | Measures your touches and suggests a limit |

The limit is the number in `limit.txt`. About 200 units are 1 mm. To change it, edit the file or run
`calibrate.py` (after `remove`), then run `try` or `install` again. If palms get through, lower it. If
your thumb is ignored, raise it. The filter does not go below 1200, so that fingertips always work.

A palm that lands gently can count as a touch for a moment, until it grows past the limit.

The filter is licensed under GPL-2.0-only.
