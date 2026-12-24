"""Assemble the added routines (the capture trim and the metrics) and print them as patches.json entries.

    pip install keystone-engine capstone
    python3 tools/metrics_asm.py            # shows where each routine lands
    python3 tools/metrics_asm.py --write    # rebuilds addons/metrics.json's code, table and hooks

The routines go in the empty gap at CODE. The counters live in RAM at STATS, above the main stack's top
(0x2404b7b0), which nothing uses after boot; the reply for the host is built at REPLY. The layout of
both is in docs/metrics.md; keep the two in step.
"""
import json
import struct
import sys

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

CODE = 0x080DFA00
STATS, REPLY = 0x2404C000, 0x2404C100
VENDOR_REQUEST = 0xB1
REPLY_LEN = 172

# Counter block (STATS + offset)
O = dict(MAGIC=0x00, CONNECTS=0x04, CAP_DROP_BYTES=0x08, CAP_DROP_EVENTS=0x0C, TRIMS=0x10, CAP_MIN=0x14,
         CAP_MAX=0x18, OUT_INCOMPLETE=0x1C, OUT_DROPS=0x20, CAP_INCOMPLETE=0x24, FB_INCOMPLETE=0x28,
         PLAY_MIN=0x2C, PLAY_MAX=0x30, PLAY_MIN_LAST=0x34, PLAY_MAX_LAST=0x38, WINDOWS=0x3C, BLOCKS=0x40,
         BUSY_LAST=0x44, BUSY_MAX=0x48, BUSY_SUM=0x4C, PERIOD_LAST=0x50, PERIOD_SUM=0x54, PERIOD_MAX=0x58,
         T0=0x5C, SAVED_LR=0x60, END=0x64)
MAGIC = 0x314D4242  # "BBM1"

# Firmware words copied into the reply as they are
FIRMWARE_WORDS = [
    0x240091F8,  # HAL tick, ms since boot
    0x240001D8,  # sample rate the host set
    0x2400950C,  # feedback value sent on EP 0x81 (10.14 << 0)
    0x24009508,  # feedback loop integrator
    0x24009504,  # playback packet trend (+1 long, -1 short)
    0x24009588,  # engine blocks played as silence (playback ring short)
    0x240095B0,  # OUT packets dropped, ring full (this 1.6 s window)
    0x240001D0,  # playback fill minimum, frames (this window)
    0x240095AC,  # playback fill maximum, frames (this window)
    0x240095B8,  # capture IN incomplete (this window)
    0x240095C0,  # feedback IN incomplete (this window)
]

def hi(v): return v >> 16
def lo(v): return v & 0xFFFF

S = f"movw {{r}}, #{lo(STATS):#x}; movt {{r}}, #{hi(STATS):#x}"

ROUTINES = []  # (name, source); assembled one after another from CODE

# Called in place of "ldr.w lr, =0x2400951c", just before the official steering reads the ring: r0 = the
# ring, r7 = its smoothed fill; r2, r4 and r5 are in use, r1, r3, r6 and ip are free.
ROUTINES.append(("cap_in", f"""
    mov ip, lr
    ldrd r1, r6, [r0, #0x10]
    subs r3, r1, r6
    it mi
    addmi.w r3, r3, #0x900
    cmp.w r3, #0x480
    ble cap_in_stats
    subs.w r3, r1, #0x240
    it mi
    addmi.w r3, r3, #0x900
    str r3, [r0, #0x14]
    mov.w r3, #0x6000
    str r3, [r7]
    {S.format(r='r1')}
    ldr r6, [r1, #{O['TRIMS']}]
    adds r6, #1
    str r6, [r1, #{O['TRIMS']}]
    mov.w r3, #0x240
cap_in_stats:
    {S.format(r='r1')}
    ldr r6, [r1, #{O['CAP_MIN']}]
    cmp r3, r6
    it lo
    strlo r3, [r1, #{O['CAP_MIN']}]
    ldr r6, [r1, #{O['CAP_MAX']}]
    cmp r3, r6
    it hi
    strhi r3, [r1, #{O['CAP_MAX']}]
    movw lr, #0x951c
    movt lr, #0x2400
    bx ip
"""))

ROUTINES.append(("cap_write", f"""
    push.w {{r4, r5, r6, r7, r8, sb, sl, lr}}
    ldrd r3, r4, [r0, #0x10]
    subs r4, r4, r3
    bgt cap_write_free
    ldr r5, [r0, #4]
    add r4, r5
cap_write_free:
    ldr r5, [r0, #8]
    subs r4, r4, r5
    it lt
    movlt r4, #0
    subs r4, r2, r4
    ble cap_write_done
    {S.format(r='r5')}
    ldr r6, [r5, #{O['CAP_DROP_BYTES']}]
    add r6, r4
    str r6, [r5, #{O['CAP_DROP_BYTES']}]
    ldr r6, [r5, #{O['CAP_DROP_EVENTS']}]
    adds r6, #1
    str r6, [r5, #{O['CAP_DROP_EVENTS']}]
cap_write_done:
    b.w #0x08066784
"""))

ROUTINES.append(("block_start", f"""
    push {{r4, r5}}
    {S.format(r='r4')}
    movw r5, #0x1004
    movt r5, #0xe000
    ldr r5, [r5]
    ldr.w ip, [r4, #{O['T0']}]
    str r5, [r4, #{O['T0']}]
    cmp.w ip, #0
    beq block_start_done
    subs.w ip, r5, ip
    str.w ip, [r4, #{O['PERIOD_LAST']}]
    ldr r5, [r4, #{O['PERIOD_SUM']}]
    add r5, ip
    str r5, [r4, #{O['PERIOD_SUM']}]
    ldr r5, [r4, #{O['PERIOD_MAX']}]
    cmp ip, r5
    it hi
    strhi.w ip, [r4, #{O['PERIOD_MAX']}]
block_start_done:
    pop {{r4, r5}}
    b.w #0x0804c3a0
"""))

ROUTINES.append(("block_mix", f"""
    {S.format(r='ip')}
    str.w lr, [ip, #{O['SAVED_LR']}]
    bl #0x0804c4b0
    {S.format(r='ip')}
    movw r3, #0x1004
    movt r3, #0xe000
    ldr r3, [r3]
    ldr.w r2, [ip, #{O['T0']}]
    subs r3, r3, r2
    str.w r3, [ip, #{O['BUSY_LAST']}]
    ldr.w r2, [ip, #{O['BUSY_MAX']}]
    cmp r3, r2
    it hi
    strhi.w r3, [ip, #{O['BUSY_MAX']}]
    ldr.w r2, [ip, #{O['BUSY_SUM']}]
    add r2, r3
    str.w r2, [ip, #{O['BUSY_SUM']}]
    ldr.w r2, [ip, #{O['BLOCKS']}]
    adds r2, #1
    str.w r2, [ip, #{O['BLOCKS']}]
    ldr.w lr, [ip, #{O['SAVED_LR']}]
    bx lr
"""))

def add_window(src, off):
    return f"""
    movw r1, #{lo(src):#x}
    movt r1, #{hi(src):#x}
    ldr r1, [r1]
    ldr r3, [r0, #{off}]
    add r3, r1
    str r3, [r0, #{off}]"""

ROUTINES.append(("window", f"""
    push {{r0, r1, r3, r4}}
    {S.format(r='r0')}{add_window(0x240095B0, O['OUT_DROPS'])}{add_window(0x240095B8, O['CAP_INCOMPLETE'])}{add_window(0x240095C0, O['FB_INCOMPLETE'])}
    movw r1, #0x01d0
    movt r1, #0x2400
    ldr r1, [r1]
    str r1, [r0, #{O['PLAY_MIN_LAST']}]
    ldr r3, [r0, #{O['PLAY_MIN']}]
    cmp r1, r3
    it lo
    strlo r1, [r0, #{O['PLAY_MIN']}]
    movw r1, #0x95ac
    movt r1, #0x2400
    ldr r1, [r1]
    str r1, [r0, #{O['PLAY_MAX_LAST']}]
    ldr r3, [r0, #{O['PLAY_MAX']}]
    cmp r1, r3
    it hi
    strhi r1, [r0, #{O['PLAY_MAX']}]
    ldr r3, [r0, #{O['WINDOWS']}]
    adds r3, #1
    str r3, [r0, #{O['WINDOWS']}]
    pop {{r0, r1, r3, r4}}
    ldr r2, [r5]
    movs r5, #0
    bx lr
"""))

ROUTINES.append(("iso_out_incomplete", f"""
    {S.format(r='r3')}
    ldr r2, [r3, #{O['OUT_INCOMPLETE']}]
    adds r2, #1
    str r2, [r3, #{O['OUT_INCOMPLETE']}]
    movs r0, #0
    bx lr
"""))

# Zeroes the counters on each SET_CONFIGURATION, but never SAVED_LR: this runs in the USB interrupt,
# which can land while the engine is inside block_mix.
ROUTINES.append(("class_init", f"""
    {S.format(r='r3')}
    movw r2, #{lo(MAGIC):#x}
    movt r2, #{hi(MAGIC):#x}
    ldr.w ip, [r3]
    cmp ip, r2
    beq class_init_count
    str r2, [r3]
    movs r2, #0
    str r2, [r3, #{O['CONNECTS']}]
class_init_count:
    ldr r2, [r3, #{O['CONNECTS']}]
    adds r2, #1
    str r2, [r3, #{O['CONNECTS']}]
    add.w ip, r3, #{O['SAVED_LR']}
    adds r3, #{O['CAP_DROP_BYTES']}
    movs r2, #0
class_init_zero:
    str r2, [r3], #4
    cmp r3, ip
    bne class_init_zero
    subs r3, #{O['SAVED_LR']}
    mov.w r2, #0x900
    str r2, [r3, #{O['CAP_MIN']}]
    movw r2, #9999
    str r2, [r3, #{O['PLAY_MIN']}]
    b.w #0x08065894
"""))

ROUTINES.append(("vendor_request", f"""
    cmp r2, #0x40
    beq vendor_type
    b.w #0x08064bfc
vendor_type:
    ldrb r2, [r1]
    cmp r2, #0xc0
    bne vendor_other
    ldrb r2, [r1, #1]
    cmp r2, #{VENDOR_REQUEST:#x}
    beq vendor_ours
vendor_other:
    b.w #0x08064c54
vendor_ours:
    push {{r4, r5, r6, lr}}
    mov r6, r1
    mov r5, r0
    movw r4, #{lo(REPLY):#x}
    movt r4, #{hi(REPLY):#x}
    movw r2, #{lo(MAGIC):#x}
    movt r2, #{hi(MAGIC):#x}
    str r2, [r4]
    movs r2, #1
    movt r2, #{REPLY_LEN}
    str r2, [r4, #4]
    movw r0, #{{table_lo}}
    movt r0, #{{table_hi}}
    add.w r1, r4, #8
    movs r3, #{len(FIRMWARE_WORDS)}
vendor_words:
    ldr r2, [r0], #4
    ldr r2, [r2]
    str r2, [r1], #4
    subs r3, #1
    bne vendor_words
    movw r0, #0x01dc
    movt r0, #0x2400
    ldr r2, [r0]
    bl ring_copy
    ldr r2, [r0, #4]
    bl ring_copy
    movw r0, #{lo(STATS + O['CONNECTS']):#x}
    movt r0, #{hi(STATS):#x}
    movs r3, #{(O['T0'] - O['CONNECTS']) // 4}
vendor_counters:
    ldr r2, [r0], #4
    str r2, [r1], #4
    subs r3, #1
    bne vendor_counters
    ldrh r2, [r6, #2]
    lsls r2, r2, #31
    bpl vendor_send
    {S.format(r='r0')}
    movs r2, #0
    str r2, [r0, #{O['BUSY_MAX']}]
    str r2, [r0, #{O['PERIOD_MAX']}]
    str r2, [r0, #{O['CAP_MAX']}]
    str r2, [r0, #{O['PLAY_MAX']}]
    mov.w r2, #0x900
    str r2, [r0, #{O['CAP_MIN']}]
    movw r2, #9999
    str r2, [r0, #{O['PLAY_MIN']}]
vendor_send:
    ldrh r2, [r6, #6]
    cmp r2, #{REPLY_LEN}
    it hi
    movhi r2, #{REPLY_LEN}
    mov r1, r4
    mov r0, r5
    pop {{r4, r5, r6, lr}}
    b.w #0x08065274
ring_copy:
    cbz r2, ring_copy_none
    ldr r3, [r2, #0x10]
    str r3, [r1], #4
    ldr r3, [r2, #0x14]
    str r3, [r1], #4
    ldr r3, [r2, #0x18]
    str r3, [r1], #4
    ldr r3, [r2, #0x1c]
    str r3, [r1], #4
    bx lr
ring_copy_none:
    movs r3, #0
    str r3, [r1], #4
    str r3, [r1], #4
    str r3, [r1], #4
    str r3, [r1], #4
    bx lr
"""))

assert 8 + 4 * len(FIRMWARE_WORDS) + 32 + (O['T0'] - O['CONNECTS']) == REPLY_LEN


def assemble():
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    addr, out, table_at = CODE, {}, None
    blobs = []
    for _ in range(2):  # second pass knows where the word table goes
        addr, blobs = CODE, []
        for name, src in ROUTINES:
            if table_at is not None:
                src = src.replace("{table_lo}", hex(lo(table_at))).replace("{table_hi}", hex(hi(table_at)))
            else:
                src = src.replace("{table_lo}", "0").replace("{table_hi}", "0")
            enc, _ = ks.asm(src.replace(";", "\n"), addr)
            blobs.append((name, addr, bytes(enc)))
            addr += len(enc)
            addr = (addr + 3) & ~3
        table_at = addr
    table = b"".join(struct.pack("<I", a) for a in FIRMWARE_WORDS)
    return blobs, table_at, table


def listing(addr, code):
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    ins = list(md.disasm(code, addr))
    assert sum(i.size for i in ins) == len(code), "every byte decodes"
    return [(i.mnemonic + " " + i.op_str).strip() for i in ins]


# Hook sites: address -> (kind, routine). "bl"/"b.w" are Thumb branches; "ptr" is a table entry.
HOOKS = {
    0x08065D74: ("bl", "cap_in"),
    0x08066780: ("b.w", "cap_write"),
    0x08041010: ("bl", "block_start"),
    0x0804104E: ("bl", "block_mix"),
    0x08066630: ("bl", "window"),
    0x08064BF8: ("b.w", "vendor_request"),
    0x08076BA0: ("ptr", "class_init"),
    0x08076BC4: ("ptr", "iso_out_incomplete"),
}


def write(path):
    """Put the assembled code, the word table and the hooks' new bytes into the add-on's table."""
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    blobs, table_at, table = assemble()
    at = {n: a for n, a, _ in blobs}
    with open(path) as f:
        addon = json.load(f)
    keep = [p for p in addon["patches"] if any(bytes.fromhex(p["old"]))]   # hooks and the release number
    code = {p["address"]: p for p in addon["patches"] if not any(bytes.fromhex(p["old"])) and "code" in p}
    whats = [p["what"] for p in sorted(code.values(), key=lambda p: int(p["address"], 16))]
    table_what = next(p["what"] for p in addon["patches"] if not any(bytes.fromhex(p["old"])) and "code" not in p)
    for p in keep:
        a = int(p["address"], 16)
        if a not in HOOKS:
            continue
        kind, name = HOOKS[a]
        if kind == "ptr":
            p["new"] = struct.pack("<I", at[name] | 1).hex()
        else:
            p["new"] = bytes(ks.asm(f"{kind} #{at[name]:#x}", a)[0]).hex()
            p["asm_new"] = f"{kind} #{at[name]:#x}"
    added = [dict(group="Metrics", address=f"{a:#010x}", old="00" * len(c), new=c.hex(), code=listing(a, c),
                  what=w) for (n, a, c), w in zip(blobs, whats)]
    added.append(dict(group="Metrics", address=f"{table_at:#010x}", old="00" * len(table), new=table.hex(),
                      what=table_what))
    first = [p for p in keep if int(p["address"], 16) == 0x08065D74]
    addon["patches"] = first + added + [p for p in keep if p not in first]
    with open(path, "w") as f:
        json.dump(addon, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("wrote", path, file=sys.stderr)


if __name__ == "__main__":
    if "--write" in sys.argv:
        import os
        write(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "addons", "metrics.json"))
        sys.exit(0)
    blobs, table_at, table = assemble()
    for name, addr, code in blobs:
        print(f"{name:20s} {addr:#010x} {len(code):4d} bytes", file=sys.stderr)
    print(f"{'word table':20s} {table_at:#010x} {len(table):4d} bytes", file=sys.stderr)
    entries = [dict(name=n, address=f"{a:#010x}", new=c.hex(), code=listing(a, c)) for n, a, c in blobs]
    entries.append(dict(name="table", address=f"{table_at:#010x}", new=table.hex()))
    json.dump(entries, sys.stdout, indent=1)
