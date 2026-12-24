# Slice 21 — motherboard controller USB recovery

## Objective

Bring back the `048d:5702` RGB controller when the kernel sees it at boot but cannot
configure it, so that the service can apply the color.

## Observations — 2026-12-24

On BIOS FQb with kernel 7.3.10 (Fedora 45), the controller sometimes answers its first USB
requests badly. The error below appears in 8 of the last 40 boots logged on this machine:

```text
usb 1-13: config index 0 descriptor too short (expected 34, got 9)
usb 1-13: config 1 has 0 interfaces, different from the descriptor's value: 1
usb 1-13: can't set config #1, error -110
```

The USB device stays present with an empty `bConfigurationValue`, no interface and no
hidraw node, and the monitor reports `expected one verified ITE RGB controller; found 0`.
On one boot the kernel recovered by itself after two new enumerations. On another it did
not try again; writing `1` then, two seconds later, `0` to the `disable` attribute of the
device's hub port made it enumerate normally, and the running service applied the color on
the udev event. The cause, in the chip, its firmware or the BIOS, is unknown.

## Behavior

After startup, `recover_controller` looks for that exact state on the verified board. It
waits 6 seconds, longer than the kernel's 5-second control timeout, checks again, then turns
the port off for 2 seconds and on again. It makes at most two attempts per service start,
and logs each one. The port is found through the device's `port` link; no port number is
recorded. A configured controller, another device or another board is never touched.

## Verification

Tests use a fake sysfs. The manual port restart was verified on hardware; the automatic one
remains to be observed on a boot where the fault occurs.
