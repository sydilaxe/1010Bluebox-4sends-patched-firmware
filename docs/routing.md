# Routing add-on: how it hooks the audio engine

The routing add-on (`addons/routing.json`, built from `src/rt_m7.c` and `src/rt_m4.c` by
`tools/routing_build.py`) goes on top of latency patch 1.2.0 (1.1.5 for 0.4.4-0.4.7, 1.1.4 before). Version 0.6.5 has **split cue** (the audio
path, 0.1.0, and the screens to set it, 0.2.x) the **USB send bus** (0.3.0) and **USB In**, the USB return as a track's input (0.4.0), the **USB MIDI** switch (0.6.0) and **USB in step** (0.6.2). It reports `bcdDevice` 2.04 and
shows **BENBOXv1**.

Addresses are flash addresses in the official desktop 1.5.5 `BLUEBOX.BIN` (the file's first byte is at
`0x08040000`). Everything below was read from that file.

**0.5.0 moved everything from the official 1.5.2 to 1.5.5** (1.5.2's addresses are in this file at commit `e288eec`).
The structures and offsets are the same; the code that differs at the hooks:

- USB Rcv keeps the audio object + `0x1000` in `r7` (was `r3`), reads its channel mask into `r4` (was `r2`) and its port
  into `r8` (was `r1`), and reads the port even when it is off. Its stack copy of the channel table is where it was.
- The final stage keeps its buffer table in `r5` (was `r6`).
- The settings table holds one more id (`0x20b`, new in 1.5.5), so the limit in `rt_def_count` / `rt_def_max` is `0x20b`.

## The engine, as far as routing needs it

The audio core (M7) runs a graph of nodes once per 32-frame block. The interface core (M4) changes it
by posting events.

| Thing | Where | Layout |
|---|---|---|
| Graph context | engine `+0x50c8` | event queues at `+4 + node × 0x604` (24-byte events, count at `+0x600`, up to 64); buses at `+0x150e4 + port × 20` (`0x080534f4`) |
| Event | | `+0` type (`0x39` = set a parameter), `+8` target, `+0xc` id (16 bits), `+0x10` value |
| Event routing | `0x08051c4c` | targets `0x18`/`0x19` are global (queue `0x18`); every other event goes to queue `0x0c` and to the target's own queue |
| Bus | | `+0` capacity, `+4` frames (0 = capacity), `+8`/`+0xc` left/right float buffers, `+0x10` silent (the first write zeroes it), `+0x11` stereo (0: the left channel only) |
| Bus ports | | `0`–`11` track inputs, `0x0c` main, `0x0d`/`0x0e` FX sends, `0x0f` phones (CUE), `0x10` OUT2, `0x11` OUT3 |
| Send record | `0x18` bytes | `+0` on, `+4` level (linear), `+8` value as set, `+0xc` idle, `+0x10` gain now, `+0x14` target. `0x0805236c(send, source, bus)` ramps the gain and adds the source into the bus; `0x080522f0(send, value)` sets it |
| Mixer node | vtable `0x0806b8cc`, process `0x0804fd5c` | strip count `+0xe68`, strips of `0x130` from `+0x20`. Per-track events `0x15d` CUE, `0x15e` OUT2, `0x15f` OUT3 (jump table `0x0804fdc4`): value / 1000 through `0x08056998`, then set on both the pre- and post-fader record |
| Channel strip | `0x0804f924` | `+6`/`+0xa` input selected; `+0x14` its post-fader bus; sends pre/post: `0x0d` `+0x40`/`+0x58`, `0x0e` `+0x70`/`+0x88`, phones `+0xa0`/`+0xb8`, OUT2 `+0xd0`/`+0xe8`, OUT3 `+0x100`/`+0x118`. Pre-fader sends read the track's input bus (port = track), post-fader ones the strip's own bus. The strip has no room for another send |
| Output node | vtable `0x0806b394`, process `0x0804e3ac` | applies the main, phones (`+0x8c`), OUT2 (`+0xac`) and OUT3 (`+0xcc`) level stages to their buses in place; `+0x88` set = Phones Src MAIN (main is copied over the phones bus) |
| Final stage | `0x080520f2` | copies the buses to the codec's buffers: phones to table `+0`/`+4`, main `+8`/`+0xc`, OUT2 `+0x10`/`+0x14`. OUT 2 Mode (global id `0x18c`, flag at context `+0x1b62a`, set = Stereo): Stereo copies the OUT2 bus; Mono puts OUT2 in mono on the left and OUT3 in mono on the right (`0x0804d23c`, (L + R) / 2) |
| USB Send | `0x0804cb44`, used at `0x0804c5b6` | audio object `+0x1500` picks which codec output pair is copied to the USB capture buffer |
| USB Rcv | `0x0804c808` | USB playback is written over the chosen port's two input channels (`+0x14fc`) |

## Split cue

New settings. Their ids are free in both cores and up to `0x20b`, the end of the M4's definitions table:

| Id | Kept in | Sent with target | Value | Saved as |
|---|---|---|---|---|
| `0x1d9` CUE B send | each track's settings | the track, 0–11 | as CUE (`0x15d`): 0–1000, the same curve | `aux1bsend` |
| `0x1da` CUE Mode | MAIN's settings | `0x0c` (MAIN); `0x18` also accepted | 0 Stereo (stock), 1 Mono | `cuemode` |

In CUE Mode Mono the PHONES jack carries two mono sends: left the CUE bus as (L + R) / 2, right the CUE B
bus as (L + R) / 2, both through the PHONES level. A stereo breakout cable gives two cue feeds, as OUT 2
Mode Mono does for OUT2/OUT3. Stereo, and Phones Src MAIN in either mode, leave the phones as stock.
CUE B follows the stock CUE Send pre/post setting: each track's two CUE B records take their on/off
from the strip's own CUE records every block.

| Site | Was | Now |
|---|---|---|
| `0x0812cea0`, `0x0812d036` (MIXER), `0x08133696`, `0x081338bc` (TRACK; the second of each for Source None) | `bl 0x0812db82` / `bl 0x08141c2e` (a track's meter: mono or stereo, from its Source) | `rt_meter_mono`: the USB In track's meter is stereo (0.4.4) |
| `0x0806668a` (USB IRQ, the clock loop's integrator step; patch 1.1.2's `bl 0x080dff54`) | `bl 0x080dff54` | `bl rt_fb_integ_hook`: as 1.1.2, and a window flagged by `rt_mix` (playback ring under 48 frames, or the silent counter `0x24009588` set) is left out of the integrator, so a host stall doesn't wind it up (0.4.6) |
| `0x08136768`, `0x081367c8` (a setting's choice count and maximum, from its definition) | `ldr r3, [pc, #...]` | `b.w rt_def_count` / `b.w rt_def_max`: as stock, except USB In, which offers OFF and the project's tracks (Chan Count, `0x113`) (0.4.6) |
| `0x08124f94` (recording starts: each rec-enabled track's Source; None makes no file, In L / In R a mono one) | `bl 0x08120848` | `bl rt_rec_source`: the USB In track reads as a stereo input, so it records in stereo even with Source None (0.4.7). The audio core records the track itself, so the file holds the USB return |
| `0x0804c4e0` (engine loop, `bl 0x08051c4c`: routes each event from the screens core) | `bl 0x08051c4c` | `bl rt_route_hook`: the routing code sees every event before it is queued, then the router runs. A node's queue (`0x0804e378`) holds 64 events and drops the rest silently, and a project load sends more than that, so from 0.4.3 the routing settings no longer depend on the queue (a saved USB In did nothing after power-on until it was changed). To 0.6.4 the mixer hook also read the queue after that, so an older value still in it could undo a newer one it had dropped; 0.6.5 takes the settings here only |
| `0x0804ff46` (mixer, after the strip loop) | `movs r1, #0xd; mov r0, r7` | `bl rt_mix_hook`: clears the CUE B bus, adds every strip with an input into it (in Mono only), then does the two instructions |
| `0x0805214c` (final stage, phones right) | `bl 0x08055dc4` (copy) | `bl rt_phones_hook`: the copy, then in Mono rewrites both phones channels. The CUE B bus is used once: a block the mixer didn't refill gives silence, not a repeat |
| `0x0804fb56` (channel strip, level for the screens) | `vldr s1, [r4, #0x30]` | `bl rt_level_hook`: when the MIXER page shows CUE B (mixer `+0xe6c` = `0x1d9`), the track's CUE B value; the page's faders are drawn from this level, so without it CUE B's faders didn't move |
| `0x0806b3a0` (output node vtable, process) | `0x0804e3ad` | `rt_out`: notes the node's address (phones level, Phones Src), then the official process |
| `0x08076be4` | `bcdDevice` 1.64 | 2.04 (0.6.4 was 2.02, 0.6.3 2.00, 0.6.2 1.98, 0.6.1 1.96, 0.6.0 1.94, 0.5.0 1.92; 0.2.0-0.4.7, on the official 1.5.2, were 1.70-1.91) |
| `0x080dff00` | "1.5.5u" | "BENBOXv1" (0.3.1-0.6.0: "1.6SU"; 0.2.3-0.3.0: "1.5.4r"). Room for 15 characters before the patch's code at `0x080dff10`; the font is 6 pixels a character and the labels are over 100 wide |

The code is at `0x080d0000` (about 2.8 KB, room to `0x080d4000`), clear of the patch's routines
(`0x080dfa00`–`0x080dffff`). Its state is at `0x2404c400`–`0x2404d000` (0.2.x-0.3.x: to `0x2404cc00`), above the metrics add-on's
counters, RAM neither core refers to (a test checks). It is set up afresh each time the bluebox starts (`rt_usb_start`, 0.6.5): the RAM outlives a restart, and to 0.6.4 what it held of the engine's nodes did too.

### The screens (M4)

How the interface core keeps settings, as far as split cue needs it:

| Thing | Where | Layout |
|---|---|---|
| Definitions | table at `*0x3001eef8`, `0x1c` bytes per id, ids up to `0x20b` (`0x0813533c`) | `+0` id, `+2` kind (`5` = list, `8` = send level), `+4` label, `+8` list names, `+0xc` list count, `+0x10`/`+0x14` min/max, `+0x18` the key a project saves it under (`0x08136808`). Made at start-up by `0x081353f8`, through `0x081353c0` (a value) and `0x0813536c` (a list) |
| Settings | object `0x30017798` | track sets at `+0xc08 + track × 0x30`, MAIN's at `+0xe78`. A set: `+4` entries (8 bytes: id, value), `+0xa` count, `+0xc` room (`0x44`). Get `0x08120848`, write `0x08120878` (only ids already in the set), add `0x081208a2`. Defaults `0x081208cc` by kind: 1 track, 2 MAIN |
| Setter | `0x08125264(settings, &channel, id, value)` | writes the set and sends `(channel, id, value)` to the audio core (`0x08108b08`); OUT 2 Mode is also sent to `0x18` |
| Getter | `0x08122150(settings, &channel, &id, &value)` | channel 0–11 a track, `0x0c` MAIN |
| Save, load | `0x08121180`, `0x081212..` | every entry of a set whose id has a key; load starts from the defaults, so an older project gets CUE B 0 and CUE Mode Stereo |
| Project apply | `0x08125d68` | after defaults or a load, resends every entry of the track sets and of MAIN's to the audio core |
| MAIN's rows | `0x0814b548`, u16 ids, zero-terminated, room for 68 | what MAIN → B lists (`0x081222f4`) |
| TRACK page | interface root `*0x3000ddb0` `+0x2ae18`; refresh `0x08133038`; encoders event `0x32` (`0x081338cc`) | knobs (`0x3d0`-byte widgets, class vtable `0x0814b63c`): FX1 `+0xcf08`, FX2 `+0xd2d8`, CUE `+0xd6a8`, OUT2 `+0xda78`, OUT3 `+0xde48`. A knob: `+0x32` track, `+0x94` setting id, `+0x98` value, `+0x2d4` touching, `+0x2d8` this touch's turn. Events: `0x167` turn, `0x168` touch (1) / release (0), `0x169` tap (the knob posts `0x16a` to its page, which moves the encoders to the knob's row: `0x08133570` sets `+0xebbc`, 1 = the sends row, 0 = the top row; a tap on a knob whose row is already selected does nothing) |
| MIXER page | setup `0x0812ec84(page, mode)`, select `0x0812ea18(page, index)` | `+0xd26c` mode (1 = sends); `+0xd270 + mode × 4` the selected index; `+0xbca0` the selected setting id; buttons `+0xbcc4 + i × 0xa0`, three rows `0x3c0` apart (sends: rows 1 and 2), labels `0x081388dc`, lit `0x081388f0`. Sends index → id at `0x0814bec0`: Pan, FX1, FX2, CUE, OUT2, OUT3, then two free. A fader shows any id through the getter (`0x0812e520`). Each fader (strip `+0x250`) has 7 little arrows (`0xa4` bytes each from `+0x218`; range `0x08141a9a`, position/shown `0x08141a68`): 0 FX1, 1 FX2, 2 CUE, 3 OUT2, 4 OUT3, 5 Pan, 6 unused. The strip refresh sets them from the track's settings (value / 1000 × 60 − 60); a switch on the selected id picks the arrow shown (`0x0812de40`: Pan 5, FX1 0, FX2 1, CUE 2, OUT2 3, OUT3 4) |

| Site | Was | Now |
|---|---|---|
| `0x081366d2` (definitions, the last one) | `bl 0x081353c0` (`0x117`) | `bl rt_defs`: that one, then CUE B (send, 0–1000, "CUE2:") and CUE Mode (list Stereo/Mono, "CUE Mode:") |
| `0x08120b48` (a track's defaults, the last) | `bl 0x081208a2` (`0x173`) | `bl rt_track_defaults`: then CUE B 0 |
| `0x08120e5c` (MAIN's defaults, the last) | `bl 0x081208a2` (`0x162`) | `bl rt_main_defaults`: then CUE Mode Stereo |
| `0x0814b556` (MAIN's rows) | `0x177` … | CUE Mode right under OUT 2 Mode, the rest one down |
| `0x0814becc` (sends index 6) | 0 | CUE B |
| `0x0812ec10` (MIXER, a sends button) | `bl 0x0812ea18` | `bl rt_select_button`: in Mono, CUE pressed while CUE is shown selects index 6 (CUE B) |
| `0x0812eddc` (MIXER setup, reselect) | `bl 0x0812ea18` | `bl rt_select`: index 6 only in Mono (else CUE); the CUE button reads "CUE2" and stays lit while CUE B is shown |
| `0x0814b66c` (knob widgets' vtable, events) | `0x081285d1` | `rt_knob_event`: the official handler, then a second tap (event `0x169`, with `+0xebbc` already 1 before it) on the TRACK page's CUE knob in Mono rebinds it to CUE2 or back (`0x081282bc`) |
| `0x08133200`, `0x08133222`, `0x08133234` (TRACK refresh, CUE knob) | `movw r3/r1/r2, #0x15d` | `bl rt_track_id_r3/r1/r2`: CUE2 while the knob shows it in Mono, else CUE; other registers kept |
| `0x0812e6d8` (MIXER fader arrow) | `bhs.w 0x0812e534` (ids `0x174` and up) | `bhs.w rt_fader_hook`: with CUE2 selected, arrow 6, then the same return |
| `0x0812e638` (MIXER strip refresh, after arrows 0-4) | `mov.w sb, #0` | `bl rt_arrow_hook`: arrow 6 set from the track's CUE2, shown in Mono; then `sb = 0` |

The M4 code is at `0x080d4000` (about 2.2 KB, room to `0x080d6000`) and keeps no state.

## USB send bus (0.3.0)

USB stays 2 channels. USB Send (`0x203`, MAIN) gets a fourth choice, **BUS** (value 3; the M7's setter
`0x0804cb44` stores it as is, from target `0x0c`). Every track gets a **USB** send (`0x1db`, 0-1000 like CUE,
key `usbsend`) into a stereo USB bus; **USB Bus** (`0x1dc`, MAIN, under USB Send, key `usbmixtype`) picks
Pre Fader (the track's input bus) or Post Fader (its post-fader bus, the default) for all tracks, as CUE Send
(`0x174`) does for CUE. A mono source reaches both sides at the same level (the send routine copies a mono
bus to both); pan is not applied to a mono track's send.

| Where | Stock | Now |
|---|---|---|
| `0x0804c5b6` (audio object, USB Send) | `ldr.w r3, [r6, #0x500]` | `bl rt_usb_hook`: notes whether USB Send is BUS (so the mixer fills the bus from the next block); BUS: copies the bus to the USB capture (`table +0x54/+0x58`) and goes on at `0x0804c5de`, past the stock copy; else `r3` as before |
| `0x0804fb56` (strip level report) | as above | also reports the track's USB value for `0x1db` |
| sends table `0x0814bece` | index 7 = 0 | `0x1db` |
| MAIN rows `0x0814b54e` | | USB Bus under USB Send, CUE Mode under OUT 2 Mode |
| `0x081334f4` (TRACK refresh) | OUT3 knob hidden (`+0x30` = 1) in OUT 2 Mode Stereo (the setting's 1; 0 is Mono) | always shown: in Stereo it is USB |
| `0x081332e6`, `0x08133308`, `0x0813331a` (TRACK refresh, `movw r3/r1/r2, #0x15f`) | OUT3 | `rt_track_out3_*`: USB in Stereo; in Mono USB while the knob shows it |

Screens: MIXER sends page, the OUT3 buttons read **USB** and are shown in OUT 2 Mode Stereo (the setup hides
them there with their vtable `+0x2c`, 1; 0 shows them); in Mono, OUT3 pressed while OUT3 is shown selects USB (index
7). Arrows: in Stereo the USB faders use OUT3's arrow 4, set from USB in the strip refresh; in Mono no arrow
(the faders still show the level). TRACK page: the OUT3 knob is USB in Stereo; in Mono a second tap flips it
OUT3/USB, as CUE/CUE2.

State: the USB bus, its 12 send records and its buffers follow the split cue state (`0x2404c400`).

## USB In (0.4.0)

**USB In** (`0x1dd`, MAIN, under USB Rcv: OFF, 1-12, key `usbintrack`) picks the track that hears the USB
return in stereo, whatever its own Source (`0x112`) says; no input port is written over. A track number above
the current track count does nothing. The track's own Source is kept, and followed if it changes meanwhile, and comes back when
USB In moves or is OFF. (To 0.6.4 the mixer strip got back the kind it had when USB In took the track: after loading a project, or
changing the Source, that track could be silent, or stereo for mono, until its Source was set again.)

| Where | Stock | Now |
|---|---|---|
| `0x0806b2c4` (input node vtable, process `0x0804d368`) | | `rt_in`: the USB In track's record (node `+0x20 + t × 0x20`: `+0` port 0-5, `+4` kind 0 none / 1 L / 2 R / 3 stereo; count `+0x1a0`) becomes port 6, stereo; its own is kept |
| `0x0804d446` (input node, a port's bus) | `bl 0x08053508` (context `+0x158a0 + port × 20`) | `rt_in_port`: port 6 is the USB return's bus (silent unless USB playback came this block) |
| `0x0804c818`, `0x0804c84a`, `0x0804c854` (USB Rcv `0x0804c808`: on switch `+0x14f7`, channel mask `+0x14f8`, port `+0x14fc`) | | while USB In is on: on, both channels, port 0, with port 0's two pointers in the routine's stack copy of the channel table (`sp + 8`/`+ 0xc`; port p's left and right are at `sp + 8 + 8p`/`sp + 0xc + 8p`) swapped for the USB return's buffers (cleared first) |
| mixer strip `+6` (source kind, from `0x112`; 0 = the strip is skipped) | | `rt_mix`: 3 for the USB In track; after, the kind of its input record, which has followed its Source (3 stereo, 1 for L or R) |

Order per block: USB Rcv (`0x08041022`), then the graph (input node, mixer, ...), then USB Send. The state now
ends at `0x2404d000` (a test checks no firmware code refers to that RAM; the M7's interrupt stack starts at
`0x24050000`, 12 KB above).

## USB MIDI (0.6.0)

**USB MIDI** (`0x1de`, a switch like MIDIStopRcv, key `usbmidi`, default ON) takes the bluebox's MIDI port off USB. It is in
the bluebox's own settings (the set at `0x30017798 + 0x737c`, made by `0x0812104e`), not a project's. TOOLS lists that
whole set but four ids (`0x0812245c`), and saves it to `settings.tml` each time it makes the list; at start-up `0x0812660c` sends
every entry to the audio core with target `0x18`. So the setting needs a definition and a default, no more.

USB MIDI is the last function in the configuration descriptor (RAM `0x240000ac`): 191 bytes and 3 interfaces come
before its interface association, 291 and 5 with it. OFF serves the first 191, opens no MIDI endpoint and sends nothing.
The computer only reads descriptors when it connects.

**The setting is applied at power-on only (0.6.3).** USB starts (`0x0805de32`) before the screens core has read the
saved settings, so the add-on starts it as before but sets the USB core's soft disconnect (`DCTL` bit 1). When the setting arrives,
or after 10 s without it, the engine loop clears that bit, which takes no time, and the computer sees the bluebox for the first
time, with or without MIDI. A later change is saved and waits for the next power-on.

0.6.0 and 0.6.1 applied a change at once, with the firmware's own reconnect code (`0x08065548`, entered at `0x0806563a`), once the
transport was stopped. That runs in the engine's loop and holds it up for over 60 ms, under a computer that may be streaming.
Waiting for power-on avoids both; the cost is that a change needs a power cycle. 1010's code still restarts USB when the cable is pulled.

This was first made for an analog input that went silent with a Brick running MIDI. The restart was not the cause: the input's
track held a recording, and USB MIDI had started the transport, so the track played that instead of its input.

**MIDI Start (official 1.5.5, by reading the code).** `0x08051a30` takes MIDI realtime messages, from the jack and from USB. Start (`0xfa`) and
Continue (`0xfb`) start the transport. Stop (`0xfc`) counts only with MIDIStopRcv (`0x117`) on. A byte at engine `+0x1b628` could
make it ignore either source or both, but the only write found sets it to 0 at power-on, so no setting reaches it. With USB MIDI OFF
no Start can arrive over USB.

| Where | Stock | Now |
|---|---|---|
| `0x080410d4` (engine loop, about every other block) | `bl 0x08065548` | `bl rt_usb_service`: at power-on, lets USB onto the bus once the setting is here; then the firmware's check |
| `0x0805de32` (power-on, USB starts) | `bl 0x080654c8` | `bl rt_usb_start`: the same, then off the bus |
| `0x08076bc8` (audio class table, three descriptor getters) | `0x080657c0` | `rt_config_desc` |
| `0x080658ee` (audio class Init) | `bl 0x08066f40` | `bl rt_midi_init`: no MIDI endpoints when OFF |
| `0x08067084` (send a MIDI message to USB) | `push {r4, lr}; sub sp, #0x10` | `b.w rt_midi_tx`: when OFF returns 1, as with no computer |
| `0x081210aa` (the own settings' last default) | `bl 0x081208a2` (`0x204`) | `bl rt_global_defaults`: then USB MIDI ON |

## USB in step (0.6.2)

An app on the computer plays one frame for each it records, so what it holds ready to play shrinks whenever the bluebox
takes more frames than it sends. The official 1.5.2 answered a 49-frame playback packet with a 49-frame recording packet
(47 likewise). 1.5.5 still notes the trend (`0x24009504`) but at 48 kHz clears it unread, and steers recording by its own
ring only, so each correction of the playback clock comes out of the computer's reserve. On a TrimUI Brick at 96 frames
that is about 48 frames, and it ran dry. Two things ask for more than that:

- **A lost USB frame interrupt.** The clock is measured by counting 1600 of them, so one lost reads as 30 Hz too fast for
  the next 1.6 s window: 48 frames. The recordings show windows 25 to 86 Hz off, in steps of about 30. That the interrupts
  are lost is inferred from the steps.
- **A pause.** When the computer stops for tens of ms the playback ring runs dry, and the feedback loop then fills it with
  about 120 extra frames from the computer. Linux doesn't set the interface again on a restart, so the firmware's own pre-fill
  doesn't run.

| Where | Stock | Now |
|---|---|---|
| `0x0806618c` (a playback packet, before the copy into the ring) | `cmp.w r0, #0x120` | `bl rt_out_hook`: counts the frames beyond 48. If the ring holds under 32, it is topped up with silence to 120 first. Then the compare |
| `0x08065db2` (a recording packet, its size chosen) | `cmp r3, r2; ldr r1, [r0]` | `bl rt_in_hook`: 48 and one frame of what is owed. Every 16 packets one frame is added or taken if both rings together hold over 272 or under 224 (smoothed as 1.5.5 does). A packet the ring can't fill is made up later. With no playback for 8 packets, 1.5.5's steering as it was |
| `0x080666b6` (the feedback window's end) | `add.w r3, r3, r5, lsr #3` | `bl rt_clock_hook`: a measurement over 15 Hz from 48 kHz and from the last one used counts only if the next window repeats it |

What one ring gains the other loses, so recording stays at 2 ms on average without steering of its own. In the emulator
it holds about 16 frames (0.3 ms) more than in 0.6.1.

## Tests

`tests/test_routing.py` runs the add-on with the real firmware around it in an emulator. Audio core: the
CUE B sends follow events and the stock pre/post switch, CUE Mode arrives from MAIN or global, mono
sources reach both sides, Stereo mixes nothing, the phones split, Stereo and Phones Src MAIN untouched,
and the mixer hook leaves the registers the mixer needs. Screens: the definitions (and the key a project
saves under) as the firmware reads them, both defaults made by the firmware's own defaults routine,
MAIN's rows, the MIXER page's CUE / CUE B and OUT3 / USB selection, labels, lights and fader arrows, the
TRACK page's CUE and OUT3 knobs, USB In through the whole USB Rcv routine, and the USB bus (post and pre fader, the copy to USB, stock choices untouched), with the page's
drawing routines replaced by recorders. The firmware's DSP routines use the M7's double-precision FPU, which unicorn's M-profile models
can't run, so the tests run them on an A-profile core in Thumb state.

For USB MIDI the tests run the power-on start, the engine loop's call, the class table, class Init and MIDI send with the device library and
the USB core's registers stubbed, and the screens' setter, list and defaults.

For USB in step they run the firmware's playback packet, recording packet and feedback window routines against a model of
the computer and the engine: lost interrupts, a 60 ms pause and a clock 300 ppm off, with and without the three hooks.

## Not done yet

- CUE2 on the TRACK page in Toggle CUE style (the page shows a toggle there instead of the CUE knob).
- On a bluebox, recording the USB In track to the SD card and USB MIDI off are still to be checked, and whether the other output
  pages that share MAIN's row list (`0x0d`–`0x12`) also show a CUE Mode row (it would do nothing there: only MAIN's is read).
- **Room for more settings:** MAIN's set holds 68 entries and now has 67; the firmware drops any past 68 without a word
  (`0x081208a2`). A second new MAIN setting needs a bigger set first. A track's set has 53.
