#!/usr/bin/env python3
"""Copy patches.json into patcher.html's <script id="manifest"> block. --check: fail if they differ."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCK = re.compile(r'(<script id="manifest" type="application/json">\n)(.*?)(\n</script>)', re.S)


def build():
    with open(os.path.join(ROOT, "patches.json")) as f:
        manifest = json.load(f)
    with open(os.path.join(ROOT, "patcher.html")) as f:
        html = f.read()
    # "</" can't end the block early: escape it the JSON way
    compact = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    new, n = BLOCK.subn(lambda m: m.group(1) + compact + m.group(3), html)
    if n != 1:
        sys.exit("patcher.html: no single manifest block")
    return html, new


def main():
    html, new = build()
    if "--check" in sys.argv:
        if html != new:
            sys.exit("patcher.html is out of date: run tools/build_html.py")
        print("patcher.html matches patches.json")
        return
    with open(os.path.join(ROOT, "patcher.html"), "w") as f:
        f.write(new)
    print("patcher.html updated" if html != new else "patcher.html already up to date")


if __name__ == "__main__":
    main()
