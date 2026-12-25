# Testing on a bluebox

The patch is checked by disassembly and by tests on the file. The open question is how the bluebox
behaves with 2 ms of buffer instead of 4, on a real host. Each step below compares the official 1.5.5
with the patched firmware on the same host, the same cable and the same settings.

## Before you start

- Keep the official `BLUEBOX.BIN` and back up your projects.
- `--check` on both files: the official one is named as official, the patched one as 1.5.5u.

## 1. It boots and looks right

- The start-up screen and the TOOLS screen read **1.5.5u**.
- Option lists that count `OFF 1 2 3 4 5 6` still show the `5`.
- A project loads, plays, records to the SD card, and MIDI in/out works as before.

- **SD card:** record several tracks at once over existing takes, stop and start again quickly, and copy files in
  microSD Mode. These are what 1010music changed in 1.5.5; the patch doesn't touch that code.

## 2. Latency (round trip)

On a TrimUI Brick with brickio: `ua_latency_test` at 64 frames, three runs each, official then patched.
On a computer: a loopback (out 1 to in 1) and your DAW's round-trip measurement, or
[jack_iodelay](https://github.com/jackaudio/tools) / Ableton's driver error compensation test.

With BrickIO Probe: loop out 1 to in 1 and compare the round trip less ALSA's buffers (the
"remainder") with the official firmware's.

Expected: 1.0 takes about 2 ms off (the playback ring). 1.1 should take up to **~8 ms** off in all
(the capture ring no longer sits full). `lsusb -v` should show `bcdDevice 1.64` and
`wMaxPacketSize 0x0126` on both audio endpoints.

## 3. Stability

- 10 minutes of duplex audio at 64 frames (brickio's DUPLEX; on a computer, a 64-sample buffer
  playing and recording). Count clicks, and with brickio the missed periods in its SUMMARY line.
- The same at 32 frames on the host, where it allows.
- Under load: other USB traffic on the same hub (a MIDI controller, a second interface), the host
  busy (another app, a UI-heavy moment).
- Start and stop the stream many times (open and close the app, change the buffer size): every
  start should be clean.
- Playback alone, and recording alone, 10 minutes each.

Expected: no more clicks or missed periods than with the official firmware. If the patched firmware
clicks where the official one doesn't, note the host, the buffer size and what was happening, and go
back with `--restore`.

## 4. What BrickIO Probe should see

What the firmware does, so each Probe measurement has something to compare against. The addresses
and code behind each point are in [firmware-notes.md](firmware-notes.md).

### Feedback rate (`/proc/asound/cardN/stream0`, "Momentary freq")

- The bluebox recomputes its feedback value once every **1.6 s** (200 windows of 8 USB frames). Linux
  reads it every 16 ms (`bRefresh` 4), so the rate should hold flat, then **step**, once per 1.6 s at
  most.
- Steps are multiples of about **0.5 Hz**: the value is built `<< 3` in 10.14, and one unit of 10.14 is
  1000 / 16384 ≈ 0.06 Hz.
- For the first ~1.6 s of a stream the value is **0**, which Linux ignores: expect exactly 48000 Hz at
  the start.
- A change faster than every 1.6 s, or a jump of many steps at once, doesn't come from the bluebox's
  loop. If a stall happens while the rate is flat, feedback isn't its cause.
- Sampling every 100 ms is plenty: report the range, the step times and the largest step.

### Fixed delay (round trip against what the host holds)

Fit round trip = host-held time × slope + intercept, across buffer sizes, for each driver. The slope
should be 1. The intercept is the fixed delay. Inside the bluebox, before the converters and USB timing
are added:

| Firmware | Playback ring | Capture ring | Engine | Inside the bluebox |
|---|---|---|---|---|
| Official 1.5.2 | 4 ms | 8 ms (sits full) | ~1.3 ms | ~13 ms |
| 1.5.3u 1.0 | 2 ms | 8 ms (sits full) | ~1.3 ms | ~11 ms |
| 1.5.3u 1.1 | 2 ms | 2 ms | ~1.3 ms | ~5 ms |

The converters and USB timing add the same amount for every firmware, so compare intercepts, not
absolute values: 1.0 should be ~2 ms below the official one (measured), and 1.1 ~6 ms below 1.0. If 1.1
isn't, the capture trim isn't working.

### When dropouts happen

Intervals between dropouts that would point at the bluebox:

| Interval | Likely source |
|---|---|
| ~1.6 s, or a multiple | its feedback loop's update |
| 16 ms | the host reading the feedback endpoint |
| 8 ms | an internal ring wrapping (384 frames) |
| 0.67 ms | the engine's 32-frame block |
| one ~2 ms gap in capture, at the start only | the 1.1 capture trim skipping the backlog (expected) |

Stalls of ~60 ms at no fixed interval point at the host or the hub, not the bluebox.

### Clock accuracy (ppm)

- Playback and capture both run from the bluebox's single clock (asynchronous, both ways), so their
  rates measured against the Brick's clock should agree. If they differ by more than the measurement's
  noise, one side is gaining or losing frames.
- The average of the feedback rate should equal the measured playback rate.

### USB bandwidth behind a hub

- Look for a `bandwidth` file next to `periodic` in the EHCI debug folder: it shows the time booked per
  hub (transaction translator), which is closer to the question than `periodic`. On older kernels
  these files are only built with debug support.
- They only cover the bluebox when it's behind a USB 2 hub. Plugged straight into the Brick, it's served
  by the full-speed controller, which they don't show.
- The 1.1 descriptors book 294 bytes instead of 320 on each audio endpoint, about 8% less each.

### usbmon

- Needs a kernel built with `usbmon`. The text interface (`/sys/kernel/debug/usb/usbmon/Nu`) cuts each
  transfer's data short but keeps each packet's length and status: enough for packet sizes, missed
  packets and the 3 feedback bytes. `/dev/usbmonN` (binary) has everything.
- Expected sizes: OUT 288 bytes, 294 when the host adds a frame; IN 288, or 282 / 294 following the
  playback trend; feedback 3 bytes.

### Inside the bluebox: the metrics add-on

With the metrics add-on ([metrics.md](metrics.md)), `bbstat -c -w 100` beside a Probe run logs what the
bluebox saw: its buffer fills, packets dropped or missed each way, capture trims, and the engine's load
and longest gap between blocks. A 60 ms stall with no gap in the engine and no missed packets was on the
host's side.

### Telling builds apart

`bcdDevice` reads 1.13 on the official firmware, and each patch build has its own:

| `bcdDevice` | Build |
|---|---|
| 1.13 | official 1.5.2 and 1.5.5 |
| 1.53 | 1.5.3u, patch 1.1.0 |
| 1.54 | 1.5.3u, patch 1.1.1 (same audio changes as 1.1.0) |
| 1.55 | 1.5.3u, patch 1.1.1 + metrics add-on 1.0.0 |
| 1.56 | 1.5.3u, patch 1.1.2 (the feedback integrator cleared at each stream start, held while the ring is nearly empty) |
| 1.57 | 1.5.3u, patch 1.1.2 + metrics add-on 1.0.1 |
| 1.58 | 1.5.3u, patch 1.1.3 (playback ring held at 144 frames, 3 ms, so a packet the host skips is not heard) |
| 1.59 | 1.5.3u, patch 1.1.3 + metrics add-on 1.0.1 |
| 1.60 | 1.5.3u, patch 1.1.4 (the feedback integrator limited to ±19.5 Hz) |
| 1.61 | 1.5.3u, patch 1.1.4 + metrics add-on 1.0.1 |
| 1.62 | 1.5.4u, patch 1.1.5 (the playback ring starts at its 144-frame target) |
| 1.63 | 1.5.4u, patch 1.1.5 + metrics add-on 1.0.2 |
| 1.64 | 1.5.5u, patch 1.2.0 (on the official 1.5.5) |
| 1.65 | 1.5.5u, patch 1.2.0 + metrics add-on 1.1.0 |
| 1.92 | 1.6SU, routing 0.5.0 on patch 1.2.0 (on the official 1.5.5) |
| 1.93 | 1.6SU, routing 0.5.0 + metrics add-on 1.1.0 |
| 1.94 | 1.6SU, routing 0.6.0 (USB MIDI on/off) on patch 1.2.0 |
| 1.95 | 1.6SU, routing 0.6.0 + metrics add-on 1.1.0 |
| 1.96 | BENBOXv1, routing 0.6.1 (0.6.0 with the new name on screen) on patch 1.2.0 |
| 1.97 | BENBOXv1, routing 0.6.1 + metrics add-on 1.1.0 |
| 1.98 | BENBOXv1, routing 0.6.2 (recording in step with playback, the ring topped up after a pause) on patch 1.2.0 |
| 1.99 | BENBOXv1, routing 0.6.2 + metrics add-on 1.1.0 |
| 2.00 | BENBOXv1, routing 0.6.3 (USB MIDI changes apply at power-on) on patch 1.2.0 |
| 2.01 | BENBOXv1, routing 0.6.3 + metrics add-on 1.1.0 |
| 2.02 | BENBOXv1, routing 0.6.4 (0.6.2 and 0.6.3 together) on patch 1.2.0 |
| 2.03 | BENBOXv1, routing 0.6.4 + metrics add-on 1.1.0 |
| 2.04 | BENBOXv1, routing 0.6.5 (a track gets its own Source back after USB In) on patch 1.2.0 |
| 2.05 | BENBOXv1, routing 0.6.5 + metrics add-on 1.1.0 |

Builds you make yourself with other changes keep the number they started from, so still label each
run with the SHA-256 of the file you flashed.

## Results

| Host | Buffer | Official round trip | Patched round trip | Clicks / missed (10 min), official → patched |
|---|---|---|---|---|
| | | | | |
