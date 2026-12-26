#!/usr/bin/env python3
"""Measures your touches, suggests a palm size limit, and saves it to limit.txt.

Remove the filter first (./palm-filter.sh remove), because it hides large touches.
"""
import select
import sys
import time
from pathlib import Path

import evdev
from evdev import ecodes as e

TOUCHSCREEN = "ILIT2901:00 222A:5539"
LIMIT_FILE = Path(__file__).resolve().parent / "limit.txt"
MARGIN = 1.1
LOWEST = 1200  # the filter does not go below this
STEPS = [
    ("keep", 8, "Tap and swipe with your FINGERTIPS and your THUMB, as you normally do."),
    ("keep", 10, "Do your usual swipes with 2, 3, 4, and 5 FINGERS."),
    ("block", 10, "Rest your PALM, then the SIDE OF YOUR HAND. Lift and rest several times."),
]


def touch_sizes(events: list[tuple[int, int]], slot: int = 0) -> list[int]:
    """Takes (code, value) of the touch axes; returns the largest size of each touch."""
    active: dict[int, int] = {}
    sizes = []
    for code, value in events:
        if code == e.ABS_MT_SLOT:
            slot = value
        elif code == e.ABS_MT_TRACKING_ID:
            if slot in active:
                sizes.append(active.pop(slot))
            if value >= 0:
                active[slot] = 0
        elif code == e.ABS_MT_TOUCH_MAJOR and slot in active:
            active[slot] = max(active[slot], value)
    return sizes + list(active.values())


def suggest(keep: list[int]) -> int:
    """The largest touch to keep, plus a margin, rounded up to 100."""
    return max(LOWEST, -int(-max(keep) * MARGIN // 100) * 100)


def record(screen: evdev.InputDevice, seconds: float) -> list[int]:
    while screen.read_one():
        pass
    slot = screen.absinfo(e.ABS_MT_SLOT).value
    events, end = [], time.time() + seconds
    while (left := end - time.time()) > 0:
        if select.select([screen], [], [], left)[0]:
            events += [(event.code, event.value) for event in screen.read() if event.type == e.EV_ABS]
    return touch_sizes(events, slot)


def main() -> None:
    screen = next((d for d in map(evdev.InputDevice, evdev.list_devices()) if d.name == TOUCHSCREEN), None)
    if screen is None:
        sys.exit("No Framework 12 touchscreen found.")
    sizes: dict[str, list[int]] = {"keep": [], "block": []}
    screen.grab()
    try:
        for number, (kind, seconds, text) in enumerate(STEPS, 1):
            input(f"\nStep {number} of {len(STEPS)}: {text}\n   Press Enter, then start. It records for {seconds} seconds. ")
            found = record(screen, seconds)
            print(f"   {len(found)} touches")
            sizes[kind] += found
    finally:
        screen.ungrab()
    if not sizes["keep"] or not sizes["block"]:
        sys.exit("\nNot enough touches. Nothing was saved.")

    limit = suggest(sizes["keep"])
    caught = sum(size > limit for size in sizes["block"])
    print(f"\nLargest normal touch: {max(sizes['keep'])}")
    print(f"Suggested limit: {limit}. It catches {caught} of {len(sizes['block'])} palm touches.")
    if caught < len(sizes["block"]) * 0.7:
        print("That is low. A thumb pressed flat may have raised the limit; you can run this again without it.")
    if input(f"Save {limit} to limit.txt? It is {LIMIT_FILE.read_text().strip()} now. [y/N] ").lower() == "y":
        LIMIT_FILE.write_text(f"{limit}\n")
        print("Saved. Apply it with ./palm-filter.sh try or ./palm-filter.sh install.")


def self_test() -> None:
    slot, track, major = e.ABS_MT_SLOT, e.ABS_MT_TRACKING_ID, e.ABS_MT_TOUCH_MAJOR
    assert touch_sizes([(track, 1), (major, 600), (major, 900), (major, 300), (track, -1)]) == [900]
    assert touch_sizes([(track, 1), (major, 600), (slot, 1), (track, 2), (major, 5000), (slot, 0), (track, -1)]) == [600, 5000]
    assert touch_sizes([(track, 1), (major, 700)], slot=3) == [700]
    assert suggest([900, 2200]) == 2500
    assert suggest([2000]) == 2200
    assert suggest([500]) == LOWEST
    print("self-test passed")


if __name__ == "__main__":
    self_test() if "--self-test" in sys.argv else main()
