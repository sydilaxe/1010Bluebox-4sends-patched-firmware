#!/usr/bin/env python3
"""Build the routing add-on's code (src/rt_m7.c, src/rt_m4.c) and write addons/routing.json.

    sudo apt-get install gcc-arm-none-eabi      # or Arm's own arm-none-eabi toolchain
    python3 tools/routing_build.py              # shows the symbols and sizes
    python3 tools/routing_build.py --write      # rewrites addons/routing.json
    python3 tools/routing_build.py --check      # fails if addons/routing.json differs from a fresh build

Different compiler versions can produce different bytes, so --check is only meaningful with the
compiler named in addons/routing.json ("built_with"). The emulator tests (tests/test_routing.py)
check what the code does whatever built it.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "addons", "routing.json")
OUT_METRICS = os.path.join(ROOT, "addons", "routing-metrics.json")
METRICS = os.path.join(ROOT, "addons", "metrics.json")
BCD_METRICS = "2.03"          # the routing build + 1, as every metrics build
CC = "arm-none-eabi-gcc"
COMMON = ["-mthumb", "-mfloat-abi=hard", "-Os", "-std=c11", "-Wall", "-Wextra", "-Werror", "-ffreestanding",
          "-fno-builtin", "-fno-tree-loop-distribute-patterns", "-ffunction-sections", "-fdata-sections",
          "-fno-common", "-nostdlib", "-nostartfiles", "-Wl,--gc-sections"]
# (source, linker script, address, flags): the audio core's code, then the screens'
M7 = ("rt_m7", 0x080D0000, ["-mcpu=cortex-m7", "-mfpu=fpv5-d16", "-Wl,-e,rt_mix_hook"])
M4 = ("rt_m4", 0x080D4000, ["-mcpu=cortex-m4", "-mfpu=fpv4-sp-d16", "-Wl,-e,rt_defs"])

VERSION = "0.6.4"
BCD = "2.02"
ID_CUEB, ID_CUE_MODE, ID_USB, ID_USB_TYPE, ID_USB_IN = 0x1D9, 0x1DA, 0x1DB, 0x1DC, 0x1DD
ROWS = 0x0814B548           # MAIN's settings rows (u16 ids, zero-terminated)
SENDS = 0x0814BEC0          # the MIXER sends page's index -> setting id table


def bl(at, to):
    """Thumb-2 BL from at to to, as 4 bytes."""
    off = to - (at + 4)
    assert -(1 << 24) <= off < (1 << 24) and off % 2 == 0
    s = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (1 - i1) ^ s, (1 - i2) ^ s
    hi = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    lo = 0xD000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return struct.pack("<HH", hi, lo)


def b_w(at, to):
    """Thumb-2 B.W (T4) from at to to, as 4 bytes: BL's encoding with bit 14 of the second half clear."""
    hi, lo = struct.unpack("<HH", bl(at, to))
    return struct.pack("<HH", hi, lo & ~0x4000)


def bcond(at, to, cond):
    """Thumb-2 conditional B.W (T3) from at to to, as 4 bytes."""
    off = to - (at + 4)
    assert -(1 << 20) <= off < (1 << 20) and off % 2 == 0
    s = (off >> 20) & 1
    j2, j1 = (off >> 19) & 1, (off >> 18) & 1
    hi = 0xF000 | (s << 10) | (cond << 6) | ((off >> 12) & 0x3F)
    lo = 0x8000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return struct.pack("<HH", hi, lo)


HS = 2


def u16s(vals):
    return struct.pack("<%dH" % len(vals), *vals)


def compile_code(core):
    name, _, flags = core
    src, ld = (os.path.join(ROOT, "src", name + ext) for ext in (".c", ".ld"))
    with tempfile.TemporaryDirectory() as d:
        elf = os.path.join(d, "rt.elf")
        binf = os.path.join(d, "rt.bin")
        subprocess.run([CC] + COMMON + flags + ["-T", ld, "-o", elf, src], check=True)
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", "-j", ".text", elf, binf], check=True)
        with open(binf, "rb") as f:
            code = f.read()
        nm = subprocess.run(["arm-none-eabi-nm", elf], check=True, capture_output=True, text=True).stdout
        syms = {}
        for line in nm.splitlines():
            v, kind, name = line.split()
            if kind in "Tt":
                syms[name] = int(v, 16)
        version = subprocess.run([CC, "-dumpversion"], capture_output=True, text=True).stdout.strip()
    if len(code) % 2:
        code += b"\0"
    return code, syms, "%s %s" % (CC, version)


def addon(m7, m4, built_with):
    code, s = m7
    code4, s4 = m4
    h = lambda b: b.hex()  # noqa: E731
    # MAIN's rows from the third (after USB Rcv, 0x204), with the zeros after them
    rows_old = [0x203, 0x172, 0x174, 0x175, 0x18C, 0x177, 0x170, 0x171, 0x18B, 0x116, 0xB5] + list(range(0x130, 0x13C)) + [0] * 4
    rows_new = [ID_USB_IN, 0x203, ID_USB_TYPE] + rows_old[1:5] + [ID_CUE_MODE] + rows_old[5:-3]
    assert len(rows_new) == len(rows_old) and rows_new[-1] == 0
    patches = [
        {"group": "Split cue", "address": "%#010x" % M7[1], "old": "00" * len(code), "new": h(code),
         "symbols": {k: "%#010x" % v for k, v in sorted(s.items(), key=lambda kv: kv[1])},
         "what": "The routing code for the audio core (src/rt_m7.c, built by tools/routing_build.py), in the "
                 "empty gap: the CUE B bus, the phones split and the hooks' entry points. Its state is at "
                 "0x2404c400, RAM neither core uses."},
        {"group": "Split cue", "address": "0x0804ff46", "old": "0d213846", "new": h(bl(0x0804FF46, s["rt_mix_hook"])),
         "asm_old": "movs r1, #0xd; mov r0, r7", "asm_new": "bl #%#x" % s["rt_mix_hook"],
         "what": "Mixer process, right after the channel-strip loop: calls rt_mix_hook, which reads this "
                 "block's CUE B and CUE Mode events, adds each strip into the CUE B bus, then does the two "
                 "instructions it replaces."},
        {"group": "Split cue", "address": "0x0805214c", "old": "03f03afe", "new": h(bl(0x0805214C, s["rt_phones_hook"])),
         "asm_old": "bl #0x8055dc4", "asm_new": "bl #%#x" % s["rt_phones_hook"],
         "what": "Final output stage, the copy of the phones bus's right channel to the codec: does that copy, "
                 "then in CUE Mode Mono makes the left channel the cue bus in mono and the right channel CUE B "
                 "in mono, through the phones level. Stereo and Phones Src MAIN are left as they are."},
        {"group": "Split cue", "address": "0x0806b3a0", "old": "ade30408",
         "new": h(struct.pack("<I", s["rt_out"] | 1)),
         "what": "Output node's vtable, process: rt_out notes where the node is (for the phones level and the "
                 "Phones Src flag), then runs the official 0x0804e3ac."},
        {"group": "Split cue", "address": "0x0804fb56", "old": "d4ed0c0a",
         "new": h(bl(0x0804FB56, s["rt_level_hook"])),
         "asm_old": "vldr s1, [r4, #0x30]", "asm_new": "bl #%#x" % s["rt_level_hook"],
         "what": "Channel strip, the level it reports to the screens for the send the MIXER page shows: "
                 "for CUE B the track's CUE B value (the stock default, +0x30, otherwise), so CUE B's "
                 "faders show their level."},
        {"group": "USB In", "address": "0x0806b2c4", "old": "69d30408",
         "new": h(struct.pack("<I", s["rt_in"] | 1)),
         "what": "Input node's vtable, process: rt_in points the USB In track's input record at the USB "
                 "return (port 6, stereo), keeping its own to put back, then runs the official 0x0804d368."},
        {"group": "USB In", "address": "0x0804d446", "old": "06f05ff8",
         "new": h(bl(0x0804D446, s["rt_in_port"])),
         "asm_old": "bl #0x8053508", "asm_new": "bl #%#x" % s["rt_in_port"],
         "what": "Input node, a track's input port bus: port 6 is the USB return's (silent if no USB "
                 "playback came this block); 0-5 as before."},
        {"group": "USB In", "address": "0x0804c818", "old": "97f8f744",
         "new": h(bl(0x0804C818, s["rt_rcv_on_hook"])),
         "asm_old": "ldrb.w r4, [r7, #0x4f7]", "asm_new": "bl #%#x" % s["rt_rcv_on_hook"],
         "what": "USB Rcv, its on switch: on while USB In is, whatever USB Rcv says."},
        {"group": "USB In", "address": "0x0804c84a", "old": "b7f8f844",
         "new": h(bl(0x0804C84A, s["rt_rcv_mask_hook"])),
         "asm_old": "ldrh.w r4, [r7, #0x4f8]", "asm_new": "bl #%#x" % s["rt_rcv_mask_hook"],
         "what": "USB Rcv, which channels: both while USB In is on."},
        {"group": "USB In", "address": "0x0804c854", "old": "d7f8fc84",
         "new": h(bl(0x0804C854, s["rt_rcv_port_hook"])),
         "asm_old": "ldr.w r8, [r7, #0x4fc]", "asm_new": "bl #%#x" % s["rt_rcv_port_hook"],
         "what": "USB Rcv, its port: while USB In is on, the USB playback goes to the USB return's own "
                 "buffers (port 0's two pointers in the routine's copy of the table swapped), so no input "
                 "port is written over."},
        {"group": "USB In", "address": "0x0812cea0", "old": "00f06ffe",
         "new": h(bl(0x0812CEA0, s4["rt_meter_mixer_hook"])),
         "asm_old": "bl #0x812db82", "asm_new": "bl #%#x" % s4["rt_meter_mixer_hook"],
         "what": "MIXER page, a track's meter set to mono or stereo from its Source: the USB In track's is stereo."},
        {"group": "USB In", "address": "0x08133696", "old": "0ef0cafa",
         "new": h(bl(0x08133696, s4["rt_meter_track_hook"])),
         "asm_old": "bl #0x8141c2e", "asm_new": "bl #%#x" % s4["rt_meter_track_hook"],
         "what": "TRACK page, the track's meter set to mono or stereo from its Source: the USB In track's is stereo."},
        {"group": "USB In", "address": "0x0812d036", "old": "00f0a4fd",
         "new": h(bl(0x0812D036, s4["rt_meter_mixer_hook"])),
         "asm_old": "bl #0x812db82", "asm_new": "bl #%#x" % s4["rt_meter_mixer_hook"],
         "what": "MIXER page, the same for a track whose Source is None (mono from setting 0x16d): the USB In track's is stereo."},
        {"group": "USB In", "address": "0x081338bc", "old": "0ef0b7f9",
         "new": h(bl(0x081338bc, s4["rt_meter_track_hook"])),
         "asm_old": "bl #0x8141c2e", "asm_new": "bl #%#x" % s4["rt_meter_track_hook"],
         "what": "TRACK page, the same for a track whose Source is None (mono from setting 0x16d): the USB In track's is stereo."},
        {"group": "USB In", "address": "0x08124f94", "old": "fbf758fc",
         "new": h(bl(0x08124F94, s4["rt_rec_source"])),
         "asm_old": "bl #0x8120848", "asm_new": "bl #%#x" % s4["rt_rec_source"],
         "what": "Recording starts, a rec-enabled track's Source (None: no file; In L / In R: mono): the USB In "
                 "track records in stereo whatever its Source, Source None included."},
        {"group": "USB clock", "address": "0x0806668a", "old": "79f063fc",
         "new": h(bl(0x0806668A, s["rt_fb_integ_hook"])),
         "asm_old": "bl #0x80dff54", "asm_new": "bl #%#x" % s["rt_fb_integ_hook"],
         "what": "The feedback window's end, the integrator update (patch 1.1.2's call): as 0x080dff54, and also leaves "
                 "the integrator as it was for a window in which the playback ring ran under a packet or the engine "
                 "played silence (rt_mix notes it each block). A stall on the host (tens of ms of lost packets) no "
                 "longer winds the integrator up, so the ring settles in seconds after it, not 20 s and more."},
        {"group": "USB clock", "address": "0x0806618c", "old": "b0f5907f",
         "new": h(bl(0x0806618C, s["rt_out_hook"])),
         "asm_old": "cmp.w r0, #0x120", "asm_new": "bl #%#x" % s["rt_out_hook"],
         "what": "A playback packet from the computer, before it is copied into the ring: counts the frames beyond "
                 "48, which the recording packets give back, and tops a ring that ran dry (the computer paused) up "
                 "with silence, so it isn't refilled from what the computer holds ready. Then the compare it replaces."},
        {"group": "USB clock", "address": "0x08065db2", "old": "93420168",
         "new": h(bl(0x08065DB2, s["rt_in_hook"])),
         "asm_old": "cmp r3, r2; ldr r1, [r0]", "asm_new": "bl #%#x" % s["rt_in_hook"],
         "what": "A recording packet's size: while the computer plays too, 48 frames and one more (or less) for each "
                 "frame playback took beyond 48, as the official 1.5.2 did and 1.5.5 no longer does, with a slow "
                 "steering by what both rings hold. Recording alone keeps 1.5.5's own steering."},
        {"group": "USB clock", "address": "0x080666b6", "old": "03ebd503",
         "new": h(bl(0x080666B6, s["rt_clock_hook"])),
         "asm_old": "add.w r3, r3, r5, lsr #3", "asm_new": "bl #%#x" % s["rt_clock_hook"],
         "what": "The feedback window's end, where the measured clock goes into the rate asked of the computer: a "
                 "measurement more than 15 Hz off counts only if the next window repeats it (a lost USB interrupt "
                 "reads as 30 Hz for one window, and pulled 48 frames from the computer)."},
        {"group": "USB In", "address": "0x08136768", "old": "0a4b1b68",
         "new": h(b_w(0x08136768, s4["rt_def_count"])),
         "asm_old": "ldr r3, [pc, #0x28]; ldr r3, [r3]", "asm_new": "b.w #%#x" % s4["rt_def_count"],
         "what": "A setting's list length (definitions table +0xc): for USB In, Chan Count + 1 (OFF and the project's tracks)."},
        {"group": "USB In", "address": "0x081367c8", "old": "0e4b1b68",
         "new": h(b_w(0x081367C8, s4["rt_def_max"])),
         "asm_old": "ldr r3, [pc, #0x38]; ldr r3, [r3]", "asm_new": "b.w #%#x" % s4["rt_def_max"],
         "what": "A setting's last value: for USB In, Chan Count, so the knob stops at the project's last track."},
        {"group": "Split cue", "address": "0x0804c4e0", "old": "05f0b4fb",
         "new": h(bl(0x0804C4E0, s["rt_route_hook"])),
         "asm_old": "bl #0x8051c4c", "asm_new": "bl #%#x" % s["rt_route_hook"],
         "what": "The engine's event loop, where it routes each event from the screens core: the routing "
                 "code sees it first (CUE B, CUE Mode, USB send, USB Bus, USB In), then the router queues it. "
                 "A queue holds 64 events, so a project load could lose ours (USB In stayed OFF after power-on)."},
        {"group": "USB send", "address": "0x0804c5b6", "old": "d6f80035",
         "new": h(bl(0x0804C5B6, s["rt_usb_hook"])),
         "asm_old": "ldr.w r3, [r6, #0x500]", "asm_new": "bl #%#x" % s["rt_usb_hook"],
         "what": "The audio object, where USB Send (0x203) picks the pair copied to the computer: with USB "
                 "Send 3 (the USB bus) rt_usb copies the bus every track's USB send (0x1db) feeds and goes "
                 "on past the stock copy; MAIN, CUE and OUT2 as before."},
        {"group": "Split cue screens", "address": "%#010x" % M4[1], "old": "00" * len(code4), "new": h(code4),
         "symbols": {k: "%#010x" % v for k, v in sorted(s4.items(), key=lambda kv: kv[1])},
         "what": "The routing code for the screens (src/rt_m4.c): the CUE B and CUE Mode settings, their "
                 "defaults, and the MIXER page's CUE / CUE B button."},
        {"group": "Split cue screens", "address": "0x081366d2", "old": "fef775fe",
         "new": h(bl(0x081366D2, s4["rt_defs"])),
         "asm_old": "bl #0x81353c0", "asm_new": "bl #%#x" % s4["rt_defs"],
         "what": "The settings' definitions, the last one (0x117): rt_defs makes it, then CUE B (0x1d9, a "
                 "0-1000 send like CUE, saved as \"aux1bsend\") and CUE Mode (0x1da, Stereo/Mono, saved as "
                 "\"cuemode\")."},
        {"group": "Split cue screens", "address": "0x08120b48", "old": "fff7abfe",
         "new": h(bl(0x08120b48, s4["rt_track_defaults"])),
         "asm_old": "bl #0x81208a2", "asm_new": "bl #%#x" % s4["rt_track_defaults"],
         "what": "A track's default settings, the last one (0x173): then CUE B at 0."},
        {"group": "Split cue screens", "address": "0x08120e5c", "old": "fff721fd",
         "new": h(bl(0x08120e5c, s4["rt_main_defaults"])),
         "asm_old": "bl #0x81208a2", "asm_new": "bl #%#x" % s4["rt_main_defaults"],
         "what": "MAIN's default settings, the last one (0x162): then CUE Mode Stereo."},
        {"group": "Split cue screens", "address": "%#010x" % (ROWS + 2 * 2), "old": h(u16s(rows_old)),
         "new": h(u16s(rows_new)),
         "what": "MAIN's settings rows (MAIN -> B): USB In right under USB Rcv (0x204), USB Bus right under USB Send (0x203), CUE Mode "
                 "right under OUT 2 Mode (0x18c); the rows after them move down. The list has room for 68."},
        {"group": "Split cue screens", "address": "%#010x" % (SENDS + 6 * 2), "old": "0000",
         "new": h(u16s([ID_CUEB])),
         "what": "The MIXER sends page's index -> setting table: index 6, unused, becomes CUE B."},
        {"group": "USB send", "address": "%#010x" % (SENDS + 7 * 2), "old": "0000",
         "new": h(u16s([ID_USB])),
         "what": "The MIXER sends page's index -> setting table: index 7, unused, becomes USB."},
        {"group": "USB send", "address": "0x081334f4", "old": "003b18bf0123", "new": "002300bf00bf",
         "asm_old": "subs r3, #0; it ne; movne r3, #1", "asm_new": "movs r3, #0; nop; nop",
         "what": "TRACK page refresh: the OUT3 knob stays shown (+0x30, 1 = hidden; stock hides it in OUT 2 "
                 "Mode Stereo, 1) in Stereo too, where it is USB."},
        {"group": "Split cue screens", "address": "0x0812ec10", "old": "fff702ff",
         "new": h(bl(0x0812EC10, s4["rt_select_button"])),
         "asm_old": "bl #0x812ea18", "asm_new": "bl #%#x" % s4["rt_select_button"],
         "what": "MIXER page, a sends button pressed: in CUE Mode Mono, CUE pressed while CUE is shown "
                 "selects CUE B (index 6) and the button reads \"CUE2\"; pressed again, CUE."},
        {"group": "Split cue screens", "address": "0x0812eddc", "old": "fff71cfe",
         "new": h(bl(0x0812EDDC, s4["rt_select"])),
         "asm_old": "bl #0x812ea18", "asm_new": "bl #%#x" % s4["rt_select"],
         "what": "MIXER page setup, reselecting what was selected: CUE B stays CUE B in Mono and becomes CUE "
                 "in Stereo; the button's label and light follow."},
        {"group": "Split cue screens", "address": "0x0812e6d8", "old": "bff42caf",
         "new": h(bcond(0x0812E6D8, s4["rt_fader_hook"], HS)),
         "asm_old": "bhs.w #0x812e534", "asm_new": "bhs.w #%#x" % s4["rt_fader_hook"],
         "what": "A MIXER fader's arrow, for setting ids the page has none for (0x174 and up): with CUE2 "
                 "selected, the faders show arrow 6 (CUE2's), then the function returns as before."},
        {"group": "Split cue screens", "address": "0x0812e638", "old": "4ff00009",
         "new": h(bl(0x0812E638, s4["rt_arrow_hook"])),
         "asm_old": "mov.w sb, #0", "asm_new": "bl #%#x" % s4["rt_arrow_hook"],
         "what": "MIXER strip refresh, after the arrows for FX1, FX2, CUE, OUT2 and OUT3 are set from the "
                 "track's settings: arrow 6, unused on stock, is set the same way from CUE2, shown in Mono."},
        {"group": "USB MIDI", "address": "0x0805de32", "old": "07f049fb",
         "new": h(bl(0x0805DE32, s["rt_usb_start"])),
         "asm_old": "bl #0x80654c8", "asm_new": "bl #%#x" % s["rt_usb_start"],
         "what": "Power-on, USB starts, before the screens core has read the saved settings: starts it as before, "
                 "but keeps it off the bus until the USB MIDI setting is here."},
        {"group": "USB MIDI", "address": "0x080410d4", "old": "24f038fa",
         "new": h(bl(0x080410D4, s["rt_usb_service"])),
         "asm_old": "bl #0x8065548", "asm_new": "bl #%#x" % s["rt_usb_service"],
         "what": "Engine loop, the firmware's USB reconnect check: after power-on, lets USB onto the bus once the "
                 "saved USB MIDI setting is here (or after 10 s), so the computer sees the bluebox with or "
                 "without its MIDI port; from then on, the check as before."},
        {"group": "USB MIDI", "address": "0x08076bc8", "old": "c1570608" * 3,
         "new": h(struct.pack("<I", s["rt_config_desc"] | 1) * 3),
         "what": "Audio class table, the configuration descriptor for each speed (0x080657c0): with USB MIDI OFF "
                 "it ends before the MIDI function (191 bytes, 3 interfaces); else as before (291, 5)."},
        {"group": "USB MIDI", "address": "0x080658ee", "old": "01f027fb",
         "new": h(bl(0x080658EE, s["rt_midi_init"])),
         "asm_old": "bl #0x8066f40", "asm_new": "bl #%#x" % s["rt_midi_init"],
         "what": "Audio class Init, where it opens the MIDI endpoints: not with USB MIDI OFF."},
        {"group": "USB MIDI", "address": "0x08067084", "old": "10b584b0",
         "new": h(b_w(0x08067084, s["rt_midi_tx"])),
         "asm_old": "push {r4, lr}; sub sp, #0x10", "asm_new": "b.w #%#x" % s["rt_midi_tx"],
         "what": "Sends a MIDI message to USB: with USB MIDI OFF it returns as if no computer were connected."},
        {"group": "USB MIDI", "address": "0x081210aa", "old": "fff7fafb",
         "new": h(bl(0x081210AA, s4["rt_global_defaults"])),
         "asm_old": "bl #0x81208a2", "asm_new": "bl #%#x" % s4["rt_global_defaults"],
         "what": "The bluebox's own settings (settings.tml, TOOLS), the last default (0x204): then USB MIDI ON."},
        {"group": "Version", "address": "0x08076be4", "old": "6401", "new": "0202",
         "what": "Device release (bcdDevice) 1.64 -> 2.02: routing 0.6.4 on patch 1.2.0, official 1.5.5 (0.6.3 was 2.00, 0.6.2 1.98, 0.6.1 1.96, 0.6.0 1.94, 0.5.0 1.92; 0.2.0-0.4.7, on official 1.5.2, were 1.70-1.91). Removing the add-on gives 1.64 back."},
        {"group": "Version", "address": "0x080dff00", "old": "312e352e35750000", "new": "42454e424f587631",  # ends at the gap's next zero
         "what": "The version the screens show, the patch's \"1.5.5u\", becomes \"BENBOXv1\" (0.3.1-0.6.0: \"1.6SU\")."},
        {"group": "Split cue screens", "address": "0x0814b66c", "old": "d1851208",
         "new": h(struct.pack("<I", s4["rt_knob_event"] | 1)),
         "what": "The knob widgets' vtable, event handler: rt_knob_event runs the official 0x081285d0, then "
                 "in CUE Mode Mono a tap on the TRACK page's CUE knob flips it between CUE and CUE2."},
    ] + [
        {"group": "Split cue screens", "address": "%#010x" % at, "old": old,
         "new": h(bl(at, s4["rt_track_id_" + reg])),
         "asm_old": "movw %s, #0x15d" % reg, "asm_new": "bl #%#x" % s4["rt_track_id_" + reg],
         "what": "TRACK page refresh, the CUE knob's setting id: CUE2 while the knob shows it in Mono, else "
                 "CUE, as before."}
        for at, reg, old in ((0x08133200, "r3", "40f25d13"), (0x08133222, "r1", "40f25d11"),
                             (0x08133234, "r2", "40f25d12"))
    ] + [
        {"group": "USB send", "address": "%#010x" % at, "old": old,
         "new": h(bl(at, s4["rt_track_out3_" + reg])),
         "asm_old": "movw %s, #0x15f" % reg, "asm_new": "bl #%#x" % s4["rt_track_out3_" + reg],
         "what": "TRACK page refresh, the OUT3 knob's setting id: USB in OUT 2 Mode Stereo, and in Mono "
                 "while the knob shows it, else OUT3, as before."}
        for at, reg, old in ((0x081332E6, "r3", "40f25f13"), (0x08133308, "r1", "40f25f11"),
                             (0x0813331A, "r2", "40f25f12"))
    ]
    return {
        "name": "routing",
        "version": VERSION,
        "title": "Routing: split cue",
        "needs": {"patch": "bluebox USB latency patch", "version": "1.2.0"},
        "shows": "BENBOXv1",
        "bcdDevice": BCD,
        "built_with": built_with,
        "description": "Split cue: CUE Mode Mono (MAIN -> B) makes the PHONES jack two mono sends, the CUE bus "
                       "on the left and a new per-track CUE B send on the right, like OUT 2 Mode Mono. On the "
                       "MIXER sends page, press CUE twice for CUE2; on the TRACK page, tap the CUE knob. Both save "
                       "with the project. USB MIDI (TOOLS) OFF takes the bluebox's MIDI port off USB. Layout and hooks: docs/routing.md.",
        "patches": patches,
    }


def with_metrics(routing):
    """The routing add-on with the metrics add-on's patches too (for BrickIO Probe), in one add-on: the
    patcher takes one at a time. Their bytes must not overlap; the release is the routing one + 0.01."""
    with open(METRICS) as f:
        metrics = json.load(f)
    assert metrics["needs"] == routing["needs"], "both on the same patch"
    a = dict(routing)
    a["name"] = "routing-metrics"
    a["title"] = routing["title"] + " + metrics " + metrics["version"]
    a["bcdDevice"] = BCD_METRICS
    a["description"] = routing["description"] + " With the metrics add-on (%s) for BrickIO Probe." % metrics["version"]
    major, minor = BCD_METRICS.split(".")
    a["patches"] = [dict(p, new="%s%02d" % (minor, int(major)),            # BCD, little-endian: 1.81 -> 81 01
                         what="Device release (bcdDevice) 1.64 -> %s: routing %s with metrics." % (BCD_METRICS, VERSION))
                    if p["address"] == "0x08076be4" else p for p in routing["patches"]]
    a["patches"] += [p for p in metrics["patches"] if p["address"] != "0x08076be4"]
    spans = sorted((int(p["address"], 16), int(p["address"], 16) + len(bytes.fromhex(p["new"])), p["address"])
                   for p in a["patches"])
    for (s0, e0, a0), (s1, e1, a1) in zip(spans, spans[1:]):
        assert e0 <= s1, "routing and metrics both patch %s / %s" % (a0, a1)
    return a


def render(a):
    return json.dumps(a, indent=2, ensure_ascii=False) + "\n"


def main():
    code, syms, built_with = compile_code(M7)
    code4, syms4, _ = compile_code(M4)
    routing = addon((code, syms), (code4, syms4), built_with)
    text = render(routing)
    text_m = render(with_metrics(routing))
    if "--check" in sys.argv:
        with open(OUT) as f:
            if f.read() != text:
                sys.exit("addons/routing.json differs from a fresh build (%s)" % built_with)
        with open(OUT_METRICS) as f:
            if f.read() != text_m:
                sys.exit("addons/routing-metrics.json differs from a fresh build (%s)" % built_with)
        print("addons/routing.json and routing-metrics.json match a fresh build")
        return
    for c, sy, core in ((code, syms, M7), (code4, syms4, M4)):
        for k, v in sorted(sy.items(), key=lambda kv: kv[1]):
            print("%#010x %s" % (v, k))
        print("%d bytes at %#x, %s" % (len(c), core[1], built_with))
    if "--write" in sys.argv:
        with open(OUT, "w") as f:
            f.write(text)
        with open(OUT_METRICS, "w") as f:
            f.write(text_m)
        print("wrote", os.path.relpath(OUT, ROOT), "and", os.path.relpath(OUT_METRICS, ROOT))


if __name__ == "__main__":
    main()
