# Routing add-on: how it hooks the audio engine

The routing add-on (`addons/routing.json`, built from `src/rt_m7.c` by `tools/routing_build.py`) goes on
top of latency patch 1.1.4. Version 0.1.0 has the **split cue** audio path only. The screens can't set
CUE Mode or CUE B yet, so on a bluebox it changes nothing you can hear until the UI part lands. It
reports `bcdDevice` 1.70 and shows **1.5.3r**.

Addresses are flash addresses in the official desktop 1.5.2 `BLUEBOX.BIN` (the file's first byte is at
`0x08040000`). Everything below was read from that file.

## The engine, as far as routing needs it

The audio core (M7) runs a graph of nodes once per 32-frame block. The interface core (M4) changes it
by posting events.

| Thing | Where | Layout |
|---|---|---|
| Graph context | engine `+0x50c8` | event queues at `+4 + node × 0x604` (24-byte events, count at `+0x600`, up to 64); buses at `+0x150e4 + port × 20` (`0x0805331c`) |
| Event | | `+0` type (`0x39` = set a parameter), `+8` target, `+0xc` id (16 bits), `+0x10` value |
| Event routing | `0x08051a8c` | targets `0x18`/`0x19` are global (queue `0x18`); every other event goes to queue `0x0c` and to the target's own queue |
| Bus | | `+0` capacity, `+4` frames (0 = capacity), `+8`/`+0xc` left/right float buffers, `+0x10` silent (the first write zeroes it), `+0x11` stereo (0: the left channel only) |
| Bus ports | | `0`–`11` track inputs, `0x0c` main, `0x0d`/`0x0e` FX sends, `0x0f` phones (CUE), `0x10` OUT2, `0x11` OUT3 |
| Send record | `0x18` bytes | `+0` on, `+4` level (linear), `+8` value as set, `+0xc` idle, `+0x10` gain now, `+0x14` target. `0x08052198(send, source, bus)` ramps the gain and adds the source into the bus; `0x0805211c(send, value)` sets it |
| Mixer node | vtable `0x0806af2c`, process `0x0804fbac` | strip count `+0xe68`, strips of `0x130` from `+0x20`. Per-track events `0x15d` CUE, `0x15e` OUT2, `0x15f` OUT3 (jump table `0x0804fc14`): value / 1000 through `0x08056830`, then set on both the pre- and post-fader record |
| Channel strip | `0x0804f774` | `+6`/`+0xa` input selected; `+0x14` its post-fader bus; sends pre/post: `0x0d` `+0x40`/`+0x58`, `0x0e` `+0x70`/`+0x88`, phones `+0xa0`/`+0xb8`, OUT2 `+0xd0`/`+0xe8`, OUT3 `+0x100`/`+0x118`. Pre-fader sends read the track's input bus (port = track), post-fader ones the strip's own bus. The strip has no room for another send |
| Output node | vtable `0x0806a9f4`, process `0x0804e21c` | applies the main, phones (`+0x8c`), OUT2 (`+0xac`) and OUT3 (`+0xcc`) level stages to their buses in place; `+0x88` set = Phones Src MAIN (main is copied over the phones bus) |
| Final stage | `0x08051f1a` | copies the buses to the codec's buffers: phones to table `+0`/`+4`, main `+8`/`+0xc`, OUT2 `+0x10`/`+0x14`. OUT 2 Mode (global id `0x18c`, flag at context `+0x1b61a`, set = Stereo): Stereo copies the OUT2 bus; Mono puts OUT2 in mono on the left and OUT3 in mono on the right (`0x0804d0ac`, (L + R) / 2) |
| USB Send | `0x0804c9c8`, used at `0x0804c452` | audio object `+0x1500` picks which codec output pair is copied to the USB capture buffer |
| USB Rcv | `0x0804c6a4` | USB playback is written over the chosen port's two input channels (`+0x14fc`) |

## Split cue

New parameters (ids above anything the stock firmware or Cobalt uses):

| Id | Target | Value |
|---|---|---|
| `0x2c0` CUE B send | track, 0–11 | as CUE (`0x15d`): the same units and curve |
| `0x2c1` CUE Mode | `0x18` (global) | 0 Stereo (stock), 1 Mono |

In CUE Mode Mono the PHONES jack carries two mono sends: left the CUE bus as (L + R) / 2, right the CUE B
bus as (L + R) / 2, both through the PHONES level. A stereo breakout cable gives two cue feeds, as OUT 2
Mode Mono does for OUT2/OUT3. Stereo, and Phones Src MAIN in either mode, leave the phones as stock.
CUE B follows the stock CUE Send pre/post setting: each track's two CUE B records take their on/off
from the strip's own CUE records every block.

| Site | Was | Now |
|---|---|---|
| `0x0804fd96` (mixer, after the strip loop) | `movs r1, #0xd; mov r0, r7` | `bl rt_mix_hook`: reads the mixer's and the global queue for `0x2c0`/`0x2c1`, clears the CUE B bus, adds every strip with an input into it (in Mono only), then does the two instructions |
| `0x08051f74` (final stage, phones right) | `bl 0x08055c5c` (copy) | `bl rt_phones_hook`: the copy, then in Mono rewrites both phones channels. The CUE B bus is used once: a block the mixer didn't refill gives silence, not a repeat |
| `0x0806aa00` (output node vtable, process) | `0x0804e21d` | `rt_out`: notes the node's address (phones level, Phones Src), then the official process |
| `0x0807623c` | `bcdDevice` 1.60 | 1.70 |
| `0x080dff00` | "1.5.3u" | "1.5.3r" |

The code is at `0x080d0000` (under 1 KB, room to `0x080d4000`), clear of the patch's routines
(`0x080dfa00`–`0x080dffff`). Its state is at `0x2404c400`–`0x2404cc00`, above the metrics add-on's
counters, RAM neither core refers to (a test checks). It initialises itself on first use (magic "4RT1").

## Tests

`tests/test_routing.py` runs the add-on with the real firmware around it in an emulator: the CUE B sends
follow events and the stock pre/post switch, mono sources reach both sides, Stereo mixes nothing, the
phones split, Stereo and Phones Src MAIN untouched, and the mixer hook leaves the registers the mixer
needs. The firmware's DSP routines use the M7's double-precision FPU, which unicorn's M-profile models
can't run, so the tests run them on an A-profile core in Thumb state.

## Not done yet

- The screens: CUE Mode row, CUE B controls, saving them in projects (the M4 side).
- The USB send bus and the USB return as an input source.
- Testing on a bluebox. Until the screens can send `0x2c0`/`0x2c1`, the build behaves as 1.1.4.
