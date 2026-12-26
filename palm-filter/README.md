# palm-filter

Makes the touchscreen of the Framework Laptop 12 ignore large touches, such as a palm.

It is a small HID-BPF filter. The kernel loads it for this touchscreen, and it marks each touch above
a size limit as a palm. The desktop then ignores that touch.

## Install

You need a kernel with HID-BPF. On Arch, install the packages:

```
sudo pacman -S --needed udev-hid-bpf clang llvm libbpf git gcc python-evdev
```

Then, in this folder:

| Command | What it does |
|---|---|
| `./palm-filter.sh try` | Loads the filter until the next restart |
| `./palm-filter.sh install` | Loads it now and at every start |
| `./palm-filter.sh remove` | Unloads and uninstalls it |

After `install`, restart once and rest your palm on the screen. If the desktop reacts to it, the
filter did not load at startup.

## Change the limit

The limit is the number in `limit.txt`. About 200 units are 1 mm. Edit it, then run `try` or
`install` again.

- If palms get through, lower it.
- If your thumb is ignored, raise it.

The filter does not go below 1200, so that fingertips always work.

## Calibrate

`calibrate.py` measures your touches and suggests a limit. It needs `sudo` to read the touchscreen.
Remove the filter first, because it hides large touches:

```
./palm-filter.sh remove
sudo ./calibrate.py
./palm-filter.sh install
```

Do not press your thumb down flat while it records normal touches. The limit goes just above your
largest normal touch, so one flat press can raise it and let palms through.

## Known limits

- A palm that lands gently can count as a touch for a moment, until it grows past the limit.
- The edge of a hand can make small touches that stay below the limit.

## License

GPL-2.0-only, see [LICENSE](LICENSE).
