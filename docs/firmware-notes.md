# bluebox desktop: the USB audio path

## Official 1.5.5 (patch 1.2.0)

SHA-256 `62c1104b…95fd0357`, 1,104,388 bytes. The layout is that of 1.5.2, described below, but almost all code
and RAM moved. **The addresses in the rest of this page are 1.5.2's.** The ones that matter in 1.5.5:

| What | 1.5.2 | 1.5.5 |
|---|---|---|
| Empty gap | `0x0808a0d0`-`0x080e0000` | `0x0808aa7c`-`0x080e0000` |
| Playback, capture ring pointers | `0x240001d8`, `0x240001dc` | `0x240001dc`, `0x240001e0` |
| Integrator, feedback value | `0x24009418`, `0x2400941c` | `0x24009508`, `0x2400950c` |
| SET_INTERFACE pre-fill, capture and playback | `0x08065146`, `0x0806520c` | `0x08065a72`, `0x08065b38` |
| Feedback window: target, integrator | `0x08065ce0`, `0x08065d16` | `0x08066654`, `0x0806668a` |
| Capture IN handler | `0x08065410` | `0x08065d3c` |
| Playback OUT handler | `0x080657b8` | `0x0806612c` |
| USB Rcv (engine side) | `0x0804c6a4` | `0x0804c808` |
| Configuration descriptor | `0x08089f90` | `0x0808a93c` |
| M7 stack top | `0x2404b6b8` | `0x2404b7b0` |

**The playback feedback loop is unchanged**, integrator and all: it is still never cleared, and still limited
at 300. The patch's changes there are the same as on 1.5.2.

**Capture is now steered.** The IN handler keeps a smoothed fill of the capture ring (`0x2400009c`, frames * 256,
a 64th of the way to the fill at each packet, 192 frames at power-on) and a packet count (`0x2400951c`). Once in
16 packets, above 200 frames it sends 49 frames, below 184 it sends 47. The playback trend no longer sets the
packet's length. The ring still fills while the host hasn't started reading: from 380 frames it takes ~2.7 s to
come down to 200 (the handler run in an emulator, `tests/test_patches.py`).

The patch moves the two thresholds to 104 and 88 (`0x08065e20`, `0x08065e28`), so the ring is held at 96, and the
smoothed fill's first value with them (`0x0808a92c`, its copy in flash). The backlog routine (`0x080dff10`) is
called at `0x08065d74`, just before the handler reads the ring, in place of a load of `lr`, which it does itself.
When it skips the backlog it also sets the smoothed fill to 96; otherwise the steering would act on the old fill.
In the emulator the ring then stays between 68 and 125 frames, measured before each packet, with the two clocks up to 20 frames a
second (417 ppm) apart. A packet needs 47 to 49.

# The same in 1.5.2

What the firmware does with USB audio, read from the official desktop 1.5.2 `BLUEBOX.BIN`
(SHA-256 `38a7944c…22607126`, 1,102,620 bytes). Addresses are flash addresses: the file's first byte
is at `0x08040000`. The tools in `tools/` find everything named here.

## The file

| Flash | What |
|---|---|
| `0x08040000` | M7 core: vector table, then code (audio engine, USB device stack) |
| `0x08089ee8`–`0x0808a0d0` | M7 `.data`, copied to RAM at `0x24000000` at start-up (the USB descriptors are in it) |
| `0x0808a0d0`–`0x080e0000` | **all zero**, nothing points into it (Cobalt puts its added code here, up to `0x080d7fac`) |
| `0x080e0000` | a second vector table: the SD-card (mass storage) mode, USB PID `0x0010` |
| `0x08100000` | M4 core: the user interface, the USB host (controllers on USB-A) |

No checksum covers the file.

## The interface

The configuration descriptor is at `0x08089f90` in the file, `0x240000a8` in RAM
(`tools/usb_descriptors.py` decodes it):

| | |
|---|---|
| Device | `368e:0018`, composite (IAD): audio plus USB MIDI |
| USB | full speed: one packet a millisecond, 48 frames at 48 kHz |
| Class | USB Audio Class 1 |
| Rate | 48 kHz only (one discrete rate) |
| Format | 2 channels each way, 24 bits in 3 bytes (`S24_3LE`) only |
| Playback | interface 1, EP `0x01`: isochronous **asynchronous**, up to 320 bytes (53 frames), `bSynchAddress` `0x81` |
| Release | `bcdDevice` 1.13 (`0x0807623c`) |
| Feedback | EP `0x81`: 3 bytes (10.14), `bInterval` 1, `bRefresh` 4 (Linux reads it every 16 ms) |
| Capture | interface 2, EP `0x82`: isochronous asynchronous, up to 320 bytes |

High speed isn't possible in firmware: `USB_CoreInit` (`0x08063318`) selects the chip's embedded
full-speed PHY, and the H7 needs an external ULPI PHY for high speed, which the board doesn't have.

**The patch declares 294 bytes on both audio endpoints** (`0x0808a006`, `0x0808a043`), the most a
packet carries: 49 frames out (the host's largest with feedback just above 48 kHz), 288 + 6 in. The
firmware already opens the capture endpoint with 294 (`0x08065162`). A USB 2 hub's transaction
translator budgets full-speed isochronous time from these numbers, so less is reserved. **And it
reports `bcdDevice` 1.62**, so a host can tell the firmware apart. Each patch build gets its own
number (1.53 was patch 1.1.0, 1.54 was 1.1.1, 1.56 was 1.1.2, 1.58 was 1.1.3, 1.60 was 1.1.4, 1.62 is 1.1.5).

## The two rings

On connection the firmware (`0x08064f68`) allocates a `0x900`-byte ring each way: 2304 bytes,
384 frames (8 ms) of 6-byte frames. The ring objects are pointed to from `0x240001d8` (playback) and
`0x240001dc` (capture):

| Offset | Field |
|---|---|
| `+0x00` | buffer |
| `+0x04` | size in bytes (`0x900`) |
| `+0x08` | bytes a frame (6) |
| `+0x10` | write index (bytes) |
| `+0x14` | read index (bytes) |
| `+0x18` | the interface's alternate setting |
| `+0x1c` | running |

Helpers: fill in frames `0x08065ddc`, read pointer `0x08065df0`, advance the read index `0x08065df8`,
write a block (capture) `0x08065e0c`. The capture writer drops what doesn't fit and never overwrites.

### SET_INTERFACE (`0x08065040`, `0x08065130` capture, `0x080651fa` playback)

The ring is cleared, the read index set to 0 and the write index to **half the ring**: 192 frames
(4 ms) of silence before the first sample. **The patch makes that a quarter, 96 frames, for capture**
(`asrs r0, r0, #1` to `#2` at `0x08065146`). **For playback it starts at 144 frames** (1.1.5; 96 from
1.1.0 to 1.1.4), the level the feedback loop holds, so a stream doesn't open 48 frames short and the
loop has no start-up transient to correct. 3/8 of the ring doesn't fit the three 16-bit instructions
there (`it lt; addlt r0, r2, #1; asrs r0, r0, #1`, a signed halving), so `0x0806520c`–`0x08065211`
become `movs r0, #0x6c; lsls r0, r0, #3; nop`: 0x360 bytes. The ring is always 0x900 bytes
(`0x08064f86`); `r2` keeps its size for the memset (`0x08068808`) that follows, and the flags these set
are overwritten before anything reads them.

### Playback: OUT packets (`0x080657b8`)

- A packet of 288 bytes (48 frames) is nominal. Longer sets `0x24009414` to +1 and shorter to −1; the
  capture side reads it.
- The packet is copied into the ring at the write index. If the ring has no room, it is dropped and
  `0x240094b8` counts it.
- The lowest and highest fill are kept (`0x240001cc` / `0x240094b4`, frames).

### Playback: the feedback loop (start-of-frame handler, around `0x08065b7a`)

Every 8 frames (`0x24009424`) the firmware adds up a 16-bit count against USB's frames
(`0x24009428`). Every 200 of those (1.6 s), it computes:

```
free  = (read - write) mod size, in frames      (free space: 384 - fill)
err   = free - 192          (free - 185 below 192)
integ = clamp(integ + err/8, -300, 300)          (0x24009418)
fb    = (integ + err/2 + measured/8) << 3       (0x2400941c, sent on EP 0x81 as 10.14)
```

So the loop holds the ring at **192 frames free, 192 full**. If the rate isn't 48 kHz it resets
to 48.0 (`0xc0000`). **The patch makes the target 240 free, 144 full** (`0x08065ce0` and `0x08065d10`; 1.1.0 to 1.1.2 made it
288 free, 96 full, which left less than a packet of slack at the ring's low point between packets, so a
single packet the host skipped played as 1 ms of silence: 3 engine blocks). Those
constants don't fit the original instruction's immediate, so the patch uses `subw`, which takes any 12-bit one.

**The integrator is never reset.** `0x24009418` is referenced in one place in the whole M7 image, this
update; only boot clears it. The stream start (SET_INTERFACE alt 1, `0x08065266`) resets the feedback to
48.0 and the window's sums, not the integrator. And the window runs while the alt setting is non-zero,
whether packets arrive or not: a host that stalls or freezes with the stream open leaves the ring empty
(err = +192, or +96 with the patch's target), so the integrator climbs 24 (12) a window and sits at +300
(+146 Hz) within about 20 s, through reconnects. Every later stream asks for that much too much; only an
over-full ring brings it back. Seen on a Brick after a freeze: the ring full (up to 367 frames) while the
feedback read 48068-48140 Hz, and linked streams running dry about once a second.

**Patch 1.1.2:** the stream start calls `0x080dff40`, which also zeroes the integrator (at `0x0806526c`,
in place of `movs r2, #0; ldr r0, =0x2400941c`, which the routine does itself, flags included). The
integrator update calls `0x080dff54` (at `0x08065d16`, in place of its two loads), which holds the
integrator in a window that ends with more than 352 frames free (fewer than 32 in the ring: the host not
sending). The proportional term and the measured rate still act.

**Patch 1.1.4:** the integrator's limit, ±300 (±146 Hz), becomes ±40 (±19.5 Hz, 400 ppm): `0x08065d1e`,
`0x08065d24`, `0x08065d4c` and the literal at `0x08065dbc`. With the ring held at 144 frames, a host that
holds less (Linux's low-latency playback at 64 frames, 136-161 frames in all) leaves the ring short of
its target however much it is asked: the integrator climbed from +31 to +166 Hz over 90 s, and the host,
sending faster than its application wrote, ran dry. A clean run keeps it within ±20.

### Playback: the engine's side (`0x0804c6a4`)

Called each engine block (`0x08040ffc`) with the block's frame count, it converts `S24_3LE` to float
(one `vdiv` a sample) into the engine's buffers. If the ring holds less than a block, the block is
silence (`0x24009490` counts it). If the host hasn't read the feedback endpoint lately (`0x240094d0`,
set to 1000 at each feedback read), the engine keeps the ring in a window itself. Every 4th block it
adds a frame below 160 frames, or drops one above max(block, 224). **The patch moves that window to
112–176** around its target (1.1.0 to 1.1.2: 64–128; `0x0804c788`, `0x0804c936`, `0x0804c93c`). Linux reads feedback, so it never takes this path.

### Capture: IN packets (`0x08065410`)

Each IN packet is 288 bytes, ±6 by the playback trend (`0x24009414`, then cleared), or what the ring
holds if that's less. Nothing else steers the capture ring.

**The capture ring sits full.** The engine writes into it from SET_INTERFACE on, but the host starts
reading IN packets a few milliseconds later, and the writer drops what doesn't fit. By the first IN
packet the ring holds 384 frames (8 ms), and since the host then reads exactly what's recorded, it
stays there. That's why the 1.0 change to the capture pre-fill measured as nothing: only the playback
half of the 4 ms showed up (round trip less the host's buffers, about 2 ms lower on a Brick).

**The patch adds a check** where the IN handler loads the ring's indexes (`0x0806545a`, now a `bl` to
`0x080dff10`, in the empty gap). The routine does the same `ldrd`, and if the ring holds more than
192 frames, moves the read index to 96 frames behind the write index (stored back, so the handler and
the ring agree) before returning. In a running stream the ring holds ~96 frames, so it acts once at
the start. If a capture-only stream drifts up, it skips 96 frames once in a long while instead of
going full. The tests run it in an emulator (`tests/test_patches.py`, `CaptureTrim`). With playback beside it, it follows the
host's clock through those ±1 frames. **Alone it has no correction**: the bluebox's clock and USB's
drift apart, and the ring slowly fills or empties until a packet is short or a block is dropped.
That's inferred from the code and hasn't been observed.

## The engine

`AudioDriverPCM3168Dual` (constructed at `0x08040dfc` with `0x200`): DMA of `0x200` words, 8 TDM
channels, so **32-frame blocks** (0.67 ms). The block callback (`0x08040ef2`) reads the playback
ring, runs the mixer and writes the capture ring (`0x08065e0c`, 192 bytes = 32 frames).

## Latency inside the bluebox

| Part | Stock | Patched |
|---|---|---|
| Playback ring | 192 frames, 4 ms | 144 frames, 3 ms (1.1.3; 96, 2 ms before) |
| Capture ring | full, 384 frames, 8 ms | 96 frames, 2 ms (1.1) |
| Engine blocks, in and out | ~1.3 ms | ~1.3 ms |
| **Round trip** | **~13.5 ms** | **~6.5 ms** |

The codec's converters add a little more on each side. On a TrimUI Brick (Linux) the measured round
trip at 64 frames, 3 periods, was 19.6 ms with the stock firmware, so about half of it was the bluebox.

## The version on screen

`"1.5.2"` is at `0x08146bd0` (M4). Three labels load it from literal pools at `0x081315a0` (TOOLS),
`0x0813a1f4` and `0x08141ab4` (the start-up screen).

**Don't edit it in place.** The linker merged the string `"2"` into its tail: `0x08146bd4` is also the
`"2"` in option lists (`OFF 1 2 3 4 5 6`, from the table at `0x0814bf54`) and a keypad
(`0x0814c790`, `0x0814ca00`). Changing the last digit changes those too. The patch writes `"1.5.4u"` (`"1.5.3u"` up to 1.1.4)
at `0x080dff00`, in the empty gap, and points the three literals at it. The UI core reads that gap
too: Cobalt runs its UI code from it.

## Not changed

The rings' size, the clock, the feedback loop's maths, packet handling, MIDI, the mixer, recording,
the SD card, the descriptors other than the two packet sizes and `bcdDevice`.

## Add-ons

The metrics add-on ([metrics.md](metrics.md)) hooks the capture IN handler, the capture ring writer,
the engine loop, the feedback loop's 1.6 s window, the standard device request handler and the audio
class table. Its notes cover what each hook keeps intact.

## The feedback value

3 bytes, 10.14, nominal `0x0c0000` (48.0). It lives in `.bss` (`0x2400941c`), so it's **0 until the
first 1.6 s window** after the stream starts; Linux ignores a zero feedback value and keeps the nominal
rate. After that it moves at most once every 1.6 s, by small steps. The loop can't produce a 60 ms
stall: if the ring runs dry the engine plays silence for one 32-frame block and goes on, and if it
overflows a 1 ms packet is dropped. A 60 ms gap is more likely the host or the hub.
