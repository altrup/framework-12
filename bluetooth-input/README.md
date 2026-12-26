# bluetooth-input

Turns the Framework Laptop 12 into a Bluetooth keyboard and touchpad for another device, and also into
a pen tablet and touchscreen if you want. The other device needs no app. It also works while the laptop
is folded.

## Use

On Arch, install the packages:

```
sudo pacman -S --needed bluez python-dbus python-gobject python-evdev framework-system
```

Your user must be in the `input` group. The screen control needs Hyprland. Then:

1. Run `./bluetooth_input.py` in a terminal. It asks for your password, to keep the keyboard on when
   the laptop is folded and to speed up the Bluetooth link.
2. On the other device, open the Bluetooth settings and select the name of this laptop.
3. The first time, type the 6-digit code from the other device into the terminal.
4. Choose a mode. Enter alone selects `k`:
   - `k`: keyboard and touchpad
   - `t`: keyboard, touchpad, pen, and touchscreen
   - `p`: pen and touchscreen only, for a folded laptop. The keys do nothing, except to stop.

   The laptop screen turns off, and the laptop does not suspend. The Caps Lock light follows the other
   device.
5. Press both Ctrl keys to stop. This also disconnects the other device.

If the other device paired with an older version of the script and something is missing, forget the
laptop there and pair again.

## Pen and touchscreen

- The pen sends its position, pressure, tilt, buttons, and eraser.
- Up to 5 fingers go to the other device as real touches, so its own touch gestures apply.
- The whole laptop screen maps to the whole screen of the other device. If the shapes differ, drawings
  look stretched. With more than one monitor, choose the monitor for the pen on the other device.
- Touches that the laptop marks as palms are left out. The [palm filter](../palm-filter/README.md)
  makes it mark more of them.

## Settings

The device names and speeds are constants at the top of the script. `./bluetooth_input.py --self-test`
checks the logic without Bluetooth.

## Start it with a double-click

kitty opens `.py` files in the editor. To run this one instead, add this to
`~/.config/kitty/launch-actions.conf`, and open the file with kitty in your file manager:

```
protocol file
file bluetooth_input.py
action launch --hold --type=os-window kitten __shebang__ confirm-always $FILE_PATH python3
```
