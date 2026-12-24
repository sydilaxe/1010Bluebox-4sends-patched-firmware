#!/usr/bin/env python3
"""Lower USB audio latency on the 1010music bluebox desktop, firmware 1.5.5 (shows 1.5.5u once patched).

Unofficial; not made, endorsed or supported by 1010music. Keep your original BLUEBOX.BIN.

    python3 patch_bluebox.py BLUEBOX.BIN --check
    python3 patch_bluebox.py BLUEBOX.BIN --output patched/BLUEBOX.BIN
    python3 patch_bluebox.py patched/BLUEBOX.BIN --restore --output original/BLUEBOX.BIN
    python3 patch_bluebox.py BLUEBOX.BIN --addon metrics --output metrics/BLUEBOX.BIN

Only the official desktop 1.5.5 file is patched, and only this patch's output is restored; restoring
gives the official file back byte for byte. Add-ons (addons/*.json) go on top of the patch: a file with
an add-on can be turned into the plain patched file, or the official one, and back. What changes, and
why: patches.json, addons/ and docs/.
"""
import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load_manifest(path=os.path.join(HERE, "patches.json")):
    with open(path) as f:
        return json.load(f)


def load_addons(folder=os.path.join(HERE, "addons")):
    """Add-on manifests by name, each with the patch's base address filled in."""
    out = {}
    if os.path.isdir(folder):
        for f in sorted(os.listdir(folder)):
            if f.endswith(".json"):
                with open(os.path.join(folder, f)) as h:
                    a = json.load(h)
                out[a["name"]] = a
    return out


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def apply(data, manifest, restore=False, base=None):
    """The file with every patch made (or undone); ValueError if a site isn't as expected."""
    base = int(base or manifest["base"], 16)
    out = bytearray(data)
    for p in manifest["patches"]:
        old, new = bytes.fromhex(p["old"]), bytes.fromhex(p["new"])
        src, dst = (new, old) if restore else (old, new)
        o = int(p["address"], 16) - base
        if o < 0 or o + len(src) > len(out) or out[o:o + len(src)] != src:
            raise ValueError("unexpected bytes at %s" % p["address"])
        out[o:o + len(dst)] = dst
    return bytes(out)


def identify(data, manifest):
    """'stock', 'patched' or None. Patched: every site patched and, undone, exactly the official file."""
    if len(data) != manifest["size"]:
        return None
    if sha256(data) == manifest["stock_sha256"]:
        return "stock"
    try:
        if sha256(apply(data, manifest, restore=True)) == manifest["stock_sha256"]:
            return "patched"
    except ValueError:
        pass
    return None


def addon_compatible(manifest, addon):
    return addon["needs"]["patch"] == manifest["name"] and addon["needs"]["version"] == manifest["version"]


def identify_full(data, manifest, addons):
    """('stock' | 'patched', add-on name or None), or None if the file is none of these."""
    kind = identify(data, manifest)
    if kind:
        return kind, None
    for name, a in addons.items():
        if not addon_compatible(manifest, a):
            continue
        try:
            under = apply(data, a, restore=True, base=manifest["base"])
        except ValueError:
            continue
        if identify(under, manifest) == "patched":
            return "patched", name
    return None


def build(data, manifest, addons, target, addon=None):
    """Turn any known file into target ('stock' or 'patched'), with addon on top if given; checked."""
    found = identify_full(data, manifest, addons)
    if found is None:
        raise ValueError("not the official %s BLUEBOX.BIN, nor this patch's output" % manifest["firmware"])
    kind, have = found
    if addon and target != "patched":
        raise ValueError("an add-on goes on the patched file")
    if addon and addon not in addons:
        raise ValueError("no add-on called %r" % addon)
    if addon and not addon_compatible(manifest, addons[addon]):
        raise ValueError("add-on %r is for patch %s" % (addon, addons[addon]["needs"]["version"]))
    if (kind, have) == (target, addon):
        raise ValueError("the file is already %s" % describe_full((kind, have), manifest, addons))
    if have:
        data = apply(data, addons[have], restore=True, base=manifest["base"])
    if kind == "patched" and target == "stock":
        data = apply(data, manifest, restore=True)
    elif kind == "stock" and target == "patched":
        data = apply(data, manifest)
    if addon:
        data = apply(data, addons[addon], base=manifest["base"])
    if identify_full(data, manifest, addons) != (target, addon) or len(data) != manifest["size"]:
        raise ValueError("output integrity check failed")
    if target == "stock" and sha256(data) != manifest["stock_sha256"]:
        raise ValueError("output integrity check failed")
    return data


def convert(data, manifest, restore):
    """Patch or restore, then check the result both ways; ValueError if anything doesn't hold."""
    kind = identify(data, manifest)
    if kind is None:
        raise ValueError("not the official %s BLUEBOX.BIN, nor this patch's output" % manifest["firmware"])
    if restore != (kind == "patched"):
        raise ValueError("the file is already %s" % ("official" if kind == "stock" else "patched"))
    out = apply(data, manifest, restore)
    ok = (sha256(out) == manifest["stock_sha256"]) if restore else (identify(out, manifest) == "patched")
    if not ok or len(out) != manifest["size"]:
        raise ValueError("output integrity check failed")
    return out


def describe(kind, manifest, shows=None):
    """What a file is, by the version its screens show (shows: an add-on's own, if it has one)."""
    if kind == "stock":
        return "official %s" % manifest["firmware"]
    return "%s %s (%s, patched)" % (manifest["firmware"].rsplit(" ", 1)[0], shows or manifest["shows"], manifest["firmware"])


def describe_full(found, manifest, addons):
    kind, addon = found
    text = describe(kind, manifest, addons[addon].get("shows") if addon else None)
    if addon:
        text = text[:-1] + " + %s add-on %s)" % (addon, addons[addon]["version"])
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description="bluebox desktop 1.5.5: lower USB audio latency (unofficial)")
    ap.add_argument("firmware", help="BLUEBOX.BIN")
    ap.add_argument("--output", "-o", help="where to write the new BLUEBOX.BIN")
    ap.add_argument("--restore", action="store_true", help="turn a patched file back into the official one")
    ap.add_argument("--check", action="store_true", help="say what the file is and what would change")
    ap.add_argument("--addon", help="also apply this add-on (addons/NAME.json), e.g. metrics")
    a = ap.parse_args(argv)
    m = load_manifest()
    addons = load_addons()

    with open(a.firmware, "rb") as f:
        data = f.read()
    found = identify_full(data, m, addons)
    if found is None:
        print("Not the official %s BLUEBOX.BIN, nor this patch's output. Refused." % m["firmware"])
        return 1
    print("%s: %s\n  sha256 %s" % (a.firmware, describe_full(found, m, addons), sha256(data)))
    shown = list(m["patches"])
    if a.addon in addons:
        shown += addons[a.addon]["patches"]
    for p in shown:
        print("  %s  %-12s %s" % (p["address"], p["group"], p["what"]))
    if a.check:
        return 0
    if not a.output:
        print("--output is needed")
        return 1
    if a.restore and a.addon:
        print("--restore gives the official file; --addon needs the patched one. Pick one.")
        return 1
    try:
        out = build(data, m, addons, "stock" if a.restore else "patched", a.addon)
    except ValueError as e:
        print("Nothing written: %s." % e)
        return 1
    with open(a.output, "wb") as f:
        f.write(out)
    print("Wrote %s: %s\n  sha256 %s" % (a.output, describe_full(identify_full(out, m, addons), m, addons), sha256(out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
