# The metrics add-on

Counters inside the bluebox, read by the host over USB while audio runs. It's an **add-on**: it goes on
top of the patch (1.1.4) and comes off again, leaving the patched file byte for byte.

| | |
|---|---|
| Table | [addons/metrics.json](../addons/metrics.json) |
| Source | [tools/metrics_asm.py](../tools/metrics_asm.py) (assembles the routines; needs keystone) |
| Tests | [tests/test_addons.py](../tests/test_addons.py): every routine run on an emulated Cortex-M |
| Host tool | [host/bbstat.c](../host/bbstat.c) |
| `bcdDevice` | 1.61 with the add-on, 1.60 without |

## Putting it on and taking it off

```bash
python3 patch_bluebox.py BLUEBOX.BIN --addon metrics -o metrics/BLUEBOX.BIN    # official or patched -> + metrics
python3 patch_bluebox.py metrics/BLUEBOX.BIN -o patched/BLUEBOX.BIN            # take it off: patch 1.1.4 again
python3 patch_bluebox.py metrics/BLUEBOX.BIN --restore -o official/BLUEBOX.BIN # all the way back
```

`--check` says which of the three a file is. The browser patcher only does the patch itself.

## Reading it

On the Brick (or any Linux host), as root:

```bash
bbstat                 # one snapshot (two reads 0.5 s apart: the clock and the load from 750 blocks)
bbstat -w 100          # every 100 ms, one line each, what changed
bbstat -w 30000        # a line every 30 s (it still reads every 500 ms)
bbstat -c -w 100 -n 3000 > run.csv
bbstat -r              # reset the peaks after reading (with -w: once a line)
bbstat -f a.bin b.bin  # saved raw replies, in order: the last, with what changed since the first
```

Build it with `cc -O2 -Wall -o bbstat host/bbstat.c`, or for the Brick:
`zig cc -target aarch64-linux-gnu.2.28 -O2 -o bbstat host/bbstat.c`.

It doesn't take the bluebox from the audio driver: a device-level vendor request goes through usbfs
without claiming an interface, so it runs beside a stream. Any program can do the same request:

| bmRequestType | bRequest | wValue | wIndex | wLength |
|---|---|---|---|---|
| `0xC0` (vendor, device, IN) | `0xB1` | bit 0: reset the peaks after the copy | 0 | up to 172 (more is fine) |

On firmware without the add-on the request stalls (EPIPE).

## What it costs

- **The request:** the bluebox does nothing until asked. Then, in its USB interrupt, it copies 43 words
  and sends them on the control endpoint (3 packets). Polling every 100 ms is about 10 µs a second.
- **In the audio path:** a few loads, adds and stores per event: per 0.67 ms engine block about 40
  instructions (two cycle-counter reads), per capture packet about 12, per capture write about 15.
  Against the M7's 400 MHz (measured: see below) that's well under 0.1 %.
- **Memory:** 0x2404c000–0x2404c1ac, above the main stack's top (0x2404b6b8), which nothing uses after
  boot (the start-up code's first stack is at 0x24050000 and is left within microseconds). No firmware
  code refers to it (a test checks both cores' images).

## The reply (layout 1, 172 bytes, little-endian 32-bit words)

| Word | Field | Source |
|---|---|---|
| 0 | magic `BBM1` (0x314D4242) | |
| 1 | layout (low 16 bits, 1) and length in bytes (high 16, 172) | |
| 2 | ms since boot | HAL tick `0x2400910c` |
| 3 | sample rate the host set | `0x240001d4` |
| 4 | feedback value, 10.14 (frames a ms × 16384); Hz = value × 1000 / 16384 | `0x2400941c` |
| 5 | feedback loop integrator (signed, ±300, ±40 from patch 1.1.4; patch 1.1.2 clears it at each stream start) | `0x24009418` |
| 6 | playback packet trend (signed: +1 a frame long, −1 short) | `0x24009414` |
| 7 | engine blocks played as silence (playback ring short): **this 1.6 s window** | `0x24009490` |
| 8 | OUT packets dropped, ring full: **this 1.6 s window** | `0x240094b8` |
| 9, 10 | playback fill low, high, frames: this window | `0x240001cc`, `0x240094b4` |
| 11 | capture IN incomplete: this window | `0x240094c0` |
| 12 | feedback IN incomplete: this window | `0x240094c8` |
| 13–16 | playback ring: write, read (bytes), alt setting, running | ring at `0x240001d8` |
| 17–20 | capture ring: the same (all 0 before the first stream) | ring at `0x240001dc` |
| 21 | connections since power-on (SET_CONFIGURATION) | add-on |
| 22, 23 | capture audio dropped, ring full: bytes, writes | add-on |
| 24 | capture trims (backlog skipped to 96 frames) | add-on |
| 25, 26 | capture fill low, high, bytes, at each IN packet | add-on |
| 27 | OUT packets the USB core reports missed (isochronous OUT incomplete) | add-on |
| 28, 29, 30 | totals of words 8, 11, 12 over finished windows (add the current window's for a running total) | add-on |
| 31, 32 | playback fill low, high, frames, over finished windows | add-on |
| 33, 34 | the same for the last finished window | add-on |
| 35 | windows finished | add-on |
| 36 | engine blocks | add-on |
| 37, 38, 39 | engine block work, CPU cycles: last, peak, total | add-on |
| 40, 41, 42 | time from one block's start to the next, cycles: last, total, peak | add-on |

Rings are 0x900 bytes (384 frames of 6 bytes); fill = (write − read) mod 0x900 / 6.

Everything from word 21 is cleared when the host configures the device (each connection). The firmware
clears words 7–12 every 1.6 s itself; the add-on adds words 8, 11 and 12 to words 28–30 first (word 7
has no total: a count that went down since the last read started again). Totals are 32-bit and wrap:
take differences between reads (unsigned) and add them up, as bbstat and the Probe do. The cycle
totals (words 39 and 41) wrap every ~10.7 s at 400 MHz, so read at least that often: a difference
across a longer stretch is wrong without any sign of it.

**Engine load** = Δ(word 39) / Δ(word 41) between two reads. One block is 32 frames, 666.7 µs at 48 kHz,
so cycles a µs = Δ(word 41) / (Δ(word 36) × 666.7); about 400 (measured on a bluebox desktop: the M7
runs at 400 MHz, not the chip's 480 MHz top). A peak gap (word 42) much above 666.7 µs
means the engine itself stalled: that tells a stall inside the bluebox from one on the host.

## How it hooks in

| Where | What |
|---|---|
| `0x0806545a` | capture IN handler: the trim routine is now the add-on's, which also records the fill |
| `0x08065e0c` | capture ring writer: enters through a drop counter |
| `0x08040ff4`, `0x0804101c` | engine loop: around the block's work, cycle counter (DWT, enabled by the firmware at boot) |
| `0x08065cbc` | the feedback loop's 1.6 s window, just before it clears its counters |
| `0x0806432c` | standard device request handler, where vendor requests go to the class: the metrics request is answered here |
| `0x080761f8`, `0x0807621c` | audio class table: Init (clear counters, then the official Init) and IsoOUTIncomplete (count; the official one is empty) |

The code is in the empty gap at 0x080dfa00–0x080dfcf0. The patch's own capture routine at 0x080dff10
stays where it is, unused while the add-on is on.

Things the routines are careful about (and the tests check):
- The engine's mix takes arguments on the stack, so its wrapper doesn't push: it keeps the return address
  in the counter block, and the connection reset never clears that word (the reset runs in the USB
  interrupt, which can land while the engine is inside the mix).
- Each hook keeps every register the code after it uses, and runs the instructions it replaced.
- Other requests go on exactly as before: standard ones to the standard handler, other vendor and class
  requests to the class.

## Changing it

Edit `tools/metrics_asm.py`, then `python3 tools/metrics_asm.py --write` puts the new code, word table and
hook branches into `addons/metrics.json`. Run the tests: one checks the table still matches what the
source assembles to. If the layout changes, raise the
layout number in both the routine and `host/bbstat.c`.
