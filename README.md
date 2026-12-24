# bluebox 4 sends firmware (work in progress)

A second unofficial firmware for the **1010music bluebox desktop, firmware 1.5.5**, built on the USB
latency patch from [1010Bluebox-patching-dev](https://github.com/sydilaxe/1010Bluebox-patching-dev)
(this repository starts from its main at 927c331, patch 1.1.4, and has patch 1.2.0, the move to 1.5.5, from routing 0.5.0 on). It adds routing:

- **Split cue:** CUE Mode Mono puts the CUE sends on the PHONES left channel and a new per-track CUE B
  send on the right, the way OUT 2 Mode Mono splits OUT2 and OUT3.
- **USB send:** a stereo USB bus with its own per-track send, picked as a fourth USB Send choice
  instead of mirroring MAIN, CUE or OUT2.
- **USB return as an input:** USB becomes its own source in the track input grid, so no analog input
  is taken over.

Split cue and the USB send bus are built as the **routing** add-on (`addons/routing.json`, 0.6.4, on patch 1.2.0; it shows
**BENBOXv1**, release 2.02). On MAIN → B set **CUE Mode** to Mono; on the MIXER sends page press **CUE** twice for each track's
**CUE2** (CUE B); on the TRACK page, tap the CUE knob a second time (the first tap selects its row as usual). Both save with the project. 0.2.0 was tried on a bluebox (the audio works); 0.2.1-0.2.5 (faders, TRACK page, version 1.5.4r, CUE2's arrow) are untested.

**USB send (0.3.0, untested):** on MAIN set **USB Send** to BUS and **USB Bus** to Pre or Post Fader. Each
track's **USB** level: on the MIXER sends page the OUT3 button (USB while OUT 2 Mode is Stereo; in Mono
press OUT3 twice); on the TRACK page the OUT3 knob (USB in Stereo; in Mono tap it a second time). Build it from the official file:

    python3 patch_bluebox.py BLUEBOX.BIN --addon routing --output routing/BLUEBOX.BIN

With the metrics add-on too, for BrickIO Probe (release 2.03): `--addon routing-metrics`.

**USB MIDI on/off (0.6.0; 0.6.3 is untested on a bluebox):** TOOLS has a **USB MIDI** switch, on by default. Off, the bluebox leaves
its MIDI port out of what it shows the computer, so only USB audio is there; the MIDI jacks still work, and a USB
controller on the same hub is a separate device that this doesn't touch. It is one of the bluebox's own settings, like Brightness: kept on the card, not in
the project. A change takes effect **the next time the bluebox is powered on** (0.6.3).
0.6.0 and 0.6.1 applied it once the transport was stopped, by restarting USB, which cut the USB audio for a moment.
With USB MIDI on, a Start from the computer plays the project, recorded tracks included, and a track that plays its recording
doesn't pass its input. No bluebox setting was found that ignores Start; MIDIStopRcv is only about Stop.

**USB in step (0.6.2, untested on a bluebox):** the bluebox sends the computer as many frames as it takes from it again, as
on 1.5.2, refills its playback buffer with silence after a pause, and ignores a one-off wrong clock measurement. Before, on
1.5.5, each of these drained what the computer held ready to play, which could end in a dropout.

**On 1.5.5 (from 0.5.0):** the same features as 0.4.7, moved to 1010music's 1.5.5, so its SD card, USB
reconnect and engine changes are in. For the official 1.5.2, use routing 0.4.7 (commit `e288eec` of this repository).

How it hooks the firmware: [docs/routing.md](docs/routing.md). **USB In (0.4.1; 0.4.0 put the return on input 1's left channel; 0.4.2 fixes the USB send controls, which had OUT 2 Mode backwards; 0.4.3 makes a saved USB In work after power-on; 0.4.4 moves to patch 1.1.5 and shows the USB In track's meter in stereo, 0.4.5 also when its Source is None; 0.4.6 lists only the project's tracks, from Chan Count; 0.4.7 lets the USB In track record to the SD card, in stereo, also with Source None):** on MAIN set **USB In** to a track number: that track hears the USB return in
stereo instead of its own source, and no input port is taken over.
**USB clock (0.4.6):** a 1.6 s window in which USB playback ran short (fewer than 48 frames in the ring, or the bluebox
played silence) is left out of the clock loop's integrator, so a stall on the host doesn't wind it up and the ring
settles again in a few seconds instead of swinging for 20 s or more. The rest of
this README is the latency patch's, as it was when copied.

---

# bluebox USB latency patch

An unofficial firmware patch for the **1010music bluebox desktop, firmware 1.5.5**, that lowers its USB
audio latency (about 3 ms less round trip) and makes it easier to schedule behind a USB 2 hub. Nothing
else changes. The patched bluebox shows **1.5.5u** on its screens and reports itself as release 1.64.

For the official 1.5.2, use patch 1.1.5 (commit `fd5ab84` of 1010Bluebox-patching-dev).

> [!WARNING]
> Not made, endorsed or supported by 1010music. Keep a copy of your original `BLUEBOX.BIN` and back up
> your projects. **Not yet tested on a bluebox:** it was read from the firmware and checked by
> disassembly and tests. Test it as in [docs/testing.md](docs/testing.md) before you rely on it.

## What it does

The bluebox keeps one 8 ms ring each way between USB and its audio engine.

- **Playback:** when the computer starts a stream, the firmware fills the ring halfway, 4 ms of
  silence, and its clock control holds it there. The patch makes that **3 ms** (144 frames; 1.1.0 to
  1.1.2 made it 2 ms, see 1.1.3 below).
- **Capture:** the firmware keeps recording into its ring from the moment the stream is selected, but
  the computer only starts reading a little later. By then the ring is full, and it **stayed full, 8 ms,
  for the whole stream** in 1.5.2. The official 1.5.5 steers it down to about 4 ms over the first ~3 s. The
  patch skips the backlog the first time the computer reads, and has the same steering hold **2 ms**.
- **Descriptors:** both audio endpoints declare 294 bytes, the most a packet ever carries, instead of
  320, so a USB 2 hub's scheduler reserves less time for them. The device release (`bcdDevice`) reads
  1.64, so a host can tell this firmware from the official one (1.13). Each patch build gets its own
  number: 1.53 was 1.1.0, 1.54 was 1.1.1, 1.56 was 1.1.2, 1.58 was 1.1.3, 1.60 was 1.1.4, 1.62 was 1.1.5, 1.64 is 1.2.0.
- **Feedback (1.1.2):** the loop that sets how fast the computer sends keeps a running correction
  (its integrator) that the official firmware never clears after power-on. A stall or a freeze with the
  stream left open winds it up to its limit, +146 Hz, and every later stream, even after reconnecting,
  asks for too much until it wears off (about 20 s of over-feeding, and linked streams running dry about
  once a second). 1.1.2 clears it whenever a playback stream starts, and holds it while the ring is
  nearly empty (under 32 frames: the computer not sending), so it can't wind up.
- **Playback cushion (1.1.3):** at 2 ms the ring dipped to ~27 frames between packets, less than one
  packet (48 frames), so each packet the computer skipped played 1 ms of silence: a click, even in a run
  with no xruns. A Brick at 64-frame buffers on the low-latency driver skips one about every 0.5 s. 1.1.3
  holds the ring at 3 ms, 144 frames, so a skipped packet is absorbed: 1 ms more output latency.
- **Feedback limit (1.1.4):** a host that holds less audio than that (the low-latency driver at 64
  frames) can't fill the ring however much it is asked, and the integrator climbed to +166 Hz over a
  run, draining the host's own buffer into xruns. 1.1.4 limits it to ±19.5 Hz (400 ppm, more than any
  crystal's error). Clean runs never reach the limit.
- **Start at the target (1.1.5):** each playback stream started with the ring at 96 frames, the
  pre-fill from 1.1.0, while the loop holds it at 144. The first windows then asked for up to ~15 Hz more
  and the ring overshot before settling, over about 15 s. 1.1.5 starts the ring at 144 frames, so a
  stream opens already where the loop wants it. Latency once running is unchanged.

- **For 1.5.5 (1.2.0):** the same patch on the new official firmware, with the capture side built around its
  new steering (above). Everything 1010music fixed in 1.5.3 to 1.5.5 is in it, SD card and recording included.

| Inside the bluebox | Official 1.5.5 | Patched (1.2.0) |
|---|---|---|
| Playback buffer | 4 ms | 3 ms |
| Capture buffer | 8 ms falling to ~4 ms over ~3 s | 2 ms |
| Audio engine (32-frame blocks, in and out) | ~1.3 ms | ~1.3 ms |

The earlier patches, on 1.5.2:

| Inside the bluebox | Official 1.5.2 | 1.5.3u 1.0 | 1.5.3u 1.1 |
|---|---|---|---|
| Playback buffer | 4 ms | 2 ms | 2 ms (3 ms from 1.1.3) |
| Capture buffer | up to 8 ms | up to 8 ms | 2 ms |
| Audio engine (32-frame blocks, in and out) | ~1.3 ms | ~1.3 ms | ~1.3 ms |

Measured on a TrimUI Brick (built-in Linux driver, `hw:` linked, behind a USB 2 hub), the round trip
less the host's buffers went from 9–15 ms (official) to 7–14 ms with 1.0: the playback half. 1.1 adds the
capture half; not yet measured.

Every change, with its address and its old and new bytes, is in [patches.json](patches.json). New code and the
version text go in empty flash. Why each change is safe: [docs/firmware-notes.md](docs/firmware-notes.md).

It helps any computer, Mac, PC, iPad or Linux; it was made for a TrimUI Brick (Linux) as the host.

## Patch your firmware

You need the official desktop 1.5.5 `BLUEBOX.BIN`, from 1010music. It is never included here.

**In your browser:** open [patcher.html](patcher.html) (download it, or the whole repository, and open it
in any modern browser). Drop your `BLUEBOX.BIN` on it and press **Patch and download**. Nothing is
uploaded.

**On the command line** (Python 3, nothing to install):

```sh
python3 patch_bluebox.py BLUEBOX.BIN --check
python3 patch_bluebox.py BLUEBOX.BIN --output patched/BLUEBOX.BIN
```

Then install the new `BLUEBOX.BIN` the same way as an official update. The start-up and TOOLS screens
read **1.5.5u**.

Only the official 1.5.5 file is accepted, by its SHA-256 (`62c1104b…95fd0357`). Other versions, the
bluebox Euro's firmware and already-modified files are refused. The output is checked both ways before
it's written.

## Go back

Drop the patched file on the same page (it offers **Restore**), or:

```sh
python3 patch_bluebox.py patched/BLUEBOX.BIN --restore --output original/BLUEBOX.BIN
```

You get the official 1.5.5 file back, byte for byte.

## Add-on: metrics

An optional extra on top of the patch: counters inside the bluebox (buffer fills, dropped and missed
packets, engine load and stalls), which the host reads over USB while audio runs, with
[host/bbstat.c](host/bbstat.c). It costs well under 0.1 % of the bluebox's processor.

```sh
python3 patch_bluebox.py BLUEBOX.BIN --addon metrics --output metrics/BLUEBOX.BIN
python3 patch_bluebox.py metrics/BLUEBOX.BIN --output patched/BLUEBOX.BIN      # take it off again
```

The bluebox reports release 1.65 with it, 1.64 without. Taking it off gives the patched file back byte
for byte, and `--restore` still goes all the way to the official file. Details:
[docs/metrics.md](docs/metrics.md).

## Stability

- **The risk:** each direction keeps 2 ms of slack instead of 4. A computer that stops sending audio
  for more than about 2 ms causes a click where the official firmware would have coped. A USB host
  queues its packets ahead, so that takes two missed milliseconds in a row. 2 ms is still two full USB
  packets, or three of the bluebox's engine blocks, of margin.
- **What doesn't change:** the buffers' size, the clock, the clock control's maths, MIDI, the mixer,
  recording, the SD card, the USB descriptors other than the two packet sizes and the release number.
- **A Windows PC** sees a new release number and may set the bluebox up again once, as for a new device.
- **Capture:** the routine only acts when the ring holds more than 4 ms, which doesn't happen in a
  running stream. It skips the backlog once at the start. From then on the official 1.5.5 steering, a
  frame more or less in one packet of 16, holds the ring around 2 ms, with or without playback.

## For developers

| | |
|---|---|
| [patches.json](patches.json) | the patch, the one source: both patchers read it |
| [patch_bluebox.py](patch_bluebox.py) | the command-line patcher |
| [patcher.html](patcher.html) | the browser patcher: one file, its table copied in by `tools/build_html.py` |
| [docs/firmware-notes.md](docs/firmware-notes.md) | the USB audio path in the firmware, with addresses |
| [docs/testing.md](docs/testing.md) | testing on a bluebox |
| [docs/context.md](docs/context.md) | the project in one page: goal, rules, firmware internals, patch history, test findings, open ideas |
| [addons/](addons) | add-ons on top of the patch: [metrics](docs/metrics.md) |
| [host/bbstat.c](host/bbstat.c) | reads the metrics on Linux (the Brick) |
| `tools/` | reading the firmware: `usb_descriptors.py`, `disasm.py`, `refs.py`, `strings.py` (the disassembler needs `pip install capstone`); `metrics_asm.py` assembles the metrics add-on (keystone) |
| `tests/` | the tests (below) |

```sh
pip install -r requirements-dev.txt
python3 -m unittest discover -s tests -v          # tables, encodings, every added routine emulated, patcher, bbstat
node tests/test_browser.cjs                       # the page's own logic, same cases
BLUEBOX_BIN=/path/to/official/BLUEBOX.BIN python3 -m unittest discover -s tests -v
BLUEBOX_BIN=/path/to/official/BLUEBOX.BIN node tests/test_browser.cjs
BLUEBOX_BIN=/path/to/official/BLUEBOX.BIN node tests/test_page.cjs   # the page in Chromium (Playwright)
```

CI runs everything that doesn't need the firmware. After changing `patches.json`, run
`python3 tools/build_html.py`. **Never commit a firmware image**, original or patched: `*.BIN` is ignored.
