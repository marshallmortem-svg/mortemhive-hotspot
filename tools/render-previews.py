#!/usr/bin/env python3
"""render-previews.py — render every OLED screen from fake-state fixtures.

No panel, no root, no luma: luma is stubbed and the dash is driven with fixed
state, so the PNGs are reproducible. Needs Pillow on the machine running it.

  tools/render-previews.py [--out DIR] [--scale 6] [--before REF]

  --before REF   also render the same fixtures through an older dash, taken
                 from git (e.g. --before v1.4), into DIR/before/ plus a
                 side-by-side sheet. Fonts the old dash wants are looked up in
                 the usual DejaVu folders.

Fixtures use placeholder identities only (N0CALL / N0TST, fake IPs).
"""
import argparse
import importlib.util
import os
import subprocess
import sys
import tempfile
import types
from datetime import datetime

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
DASH = os.path.join(KIT, "image", "scripts", "hotspot-oled-dash.py")
FONT_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF", "/usr/share/fonts/dejavu")

FIXED_NOW = datetime(2026, 12, 28, 21, 41, 0)        # 9:41 PM
FIXED_TS = 1798000000.0                               # comet phase 0


def stub_luma():
    """Minimal luma.* stand-ins so the dash imports without hardware."""
    for name in ("luma", "luma.core", "luma.core.interface", "luma.core.interface.serial",
                 "luma.oled", "luma.oled.device"):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["luma.core.interface.serial"].i2c = lambda **kw: None
    sys.modules["luma.oled.device"].ssd1306 = sys.modules["luma.oled.device"].sh1106 = \
        lambda *a, **kw: None


class FakeDev(object):
    def __init__(self):
        self.frames = []

    def display(self, img):
        self.frames.append(img.copy())


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW


def load_dash(path, tag):
    stub_luma()
    src = open(path, encoding="utf-8").read()
    if not os.path.isdir("/usr/share/fonts/truetype/dejavu"):
        for d in FONT_DIRS:
            if os.path.isdir(d):
                src = src.replace('"/usr/share/fonts/truetype/dejavu"', repr(d), 1)
                break
    tmp = os.path.join(tempfile.mkdtemp(), "dash_%s.py" % tag)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(src)
    spec = importlib.util.spec_from_file_location("dash_" + tag, tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # deterministic clock + no sleeping (v1.4 calls time.time()/sleep directly)
    mod.datetime = FixedDateTime
    mod.time = types.SimpleNamespace(time=lambda: FIXED_TS, sleep=lambda s: None,
                                     monotonic=lambda: 0.0)
    if hasattr(mod, "_now_ts"):
        mod._now_ts = lambda: mod._FAKE_TS
        mod._now = lambda: FIXED_NOW
    mod._FAKE_TS = FIXED_TS
    return mod


def base_state(**kw):
    st = {"mode": "DMR", "tg": None, "last": None, "raw_last": None, "live": False, "age": 999,
          "ber": None, "rssi": None, "net": "2NET\u2713", "ip_last": "42", "online": True,
          "why": "", "uv": False}
    st.update(kw)
    return st


# name -> (screen, identity, state, extra)
FIXTURES = [
    ("01-status-normal", "status", True,
     base_state(tg="91", last="N0TST", raw_last="3100001", age=300)),
    ("02-status-live", "status", True,
     base_state(tg="3100", last="N0TST", raw_last="3100001", live=True, age=4, ber="0.4")),
    ("03-status-tx", "status", True,
     base_state(tg="91", last="N0CALL", raw_last="3109999", live=True, age=2)),
    ("04-status-why-not-tx", "status", True,
     base_state(why="SET N1 PASSWORD", net="-")),
    ("05-status-unconfigured", "status", False, base_state(net="-", ip_last="?")),
    ("06-status-listening-offline-uv", "status", True,
     base_state(online=False, uv=True, net="1NET\u2713", mode="Idle")),
    ("07-wifi", "wifi", True, base_state()),
    ("08-wifi-weak-long-ssid", "wifi", True, base_state()),
    ("09-vitals", "vitals", True, base_state()),
]

WIFI = {"07-wifi": (-58, "EXAMPLE_NET"), "08-wifi-weak-long-ssid": (-81, "EXAMPLE_Very_Long_Network_5G")}
IPS = {"08-wifi-weak-long-ssid": "192.168.100.200"}


def render(mod, name, screen, configured, st):
    mod.CALLSIGN, mod.DMR_ID, mod.FREQ = "N0CALL", "3109999", "438.8000"
    mod.CONFIGURED = configured
    if not configured:
        mod.DMR_ID = "1234567"
    dbm, ssid = WIFI.get(name, (-58, "EXAMPLE_NET"))
    mod.get_wifi = lambda: (dbm, ssid)
    mod.get_net_info = lambda: (IPS.get(name, "192.168.1.42"), st["online"])
    mod.get_temp = lambda: "48.3"
    mod.get_uptime = lambda: "3d 4h"
    mod.under_voltage = lambda: st["uv"]
    os.getloadavg = lambda: (0.42, 0.38, 0.30)
    dev = FakeDev()
    if screen == "status":
        mod.draw_status(dev, st)
    elif screen == "wifi":
        mod.draw_wifi(dev, st)
    elif screen == "vitals":
        mod.draw_vitals(dev, st)
    return dev.frames[-1]


def oled_look(img, scale):
    """1-bit frame -> nearest-neighbour upscale, lit pixels in OLED white."""
    rgb = Image.new("RGB", img.size, (0, 0, 0))
    rgb.paste((235, 240, 255), mask=img)
    return rgb.resize((img.width * scale, img.height * scale), Image.NEAREST)


def label(draw, xy, text, font=None):
    draw.text(xy, text, fill=(150, 150, 160))


def contact_sheet(items, path, scale=3, cols=3, pad=16):
    tw, th = 128 * scale, 64 * scale
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + pad + 14) + pad), (24, 24, 28))
    d = ImageDraw.Draw(sheet)
    for i, (name, img) in enumerate(items):
        x = pad + (i % cols) * (tw + pad)
        y = pad + (i // cols) * (th + pad + 14)
        d.rectangle([x - 2, y - 2, x + tw + 1, y + th + 1], outline=(70, 70, 80))
        sheet.paste(oled_look(img, scale), (x, y))
        label(d, (x, y + th + 3), name)
    sheet.save(path)


def pairs_sheet(pairs, path, scale=3, pad=16):
    tw, th = 128 * scale, 64 * scale
    sheet = Image.new("RGB", (2 * tw + 3 * pad, len(pairs) * (th + pad + 14) + pad + 14), (24, 24, 28))
    d = ImageDraw.Draw(sheet)
    label(d, (pad, 4), "before (v1.4)")
    label(d, (2 * pad + tw, 4), "after (ui-v1.5)")
    for i, (name, a, b) in enumerate(pairs):
        y = pad + 14 + i * (th + pad + 14)
        for j, img in enumerate((a, b)):
            x = pad + j * (tw + pad)
            d.rectangle([x - 2, y - 2, x + tw + 1, y + th + 1], outline=(70, 70, 80))
            sheet.paste(oled_look(img, scale), (x, y))
        label(d, (pad, y + th + 3), name)
    sheet.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(KIT, "previews"))
    ap.add_argument("--scale", type=int, default=6)
    ap.add_argument("--before", default=None, help="git ref of an older dash, e.g. v1.4")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    mod = load_dash(DASH, "after")
    after = []
    for name, screen, conf, st in FIXTURES:
        img = render(mod, name, screen, conf, dict(st))
        oled_look(img, a.scale).save(os.path.join(a.out, name + ".png"))
        img.save(os.path.join(a.out, name + "@1x.png"))
        after.append((name, img))
    contact_sheet(after, os.path.join(a.out, "contact-sheet.png"))
    print("wrote %d screens + contact-sheet.png to %s" % (len(after), a.out))
    if a.before:
        src = subprocess.check_output(["git", "-C", KIT, "show",
                                       "%s:image/scripts/hotspot-oled-dash.py" % a.before])
        tmp = os.path.join(tempfile.mkdtemp(), "dash-before.py")
        with open(tmp, "wb") as fh:
            fh.write(src)
        old = load_dash(tmp, "before")
        bdir = os.path.join(a.out, "before")
        os.makedirs(bdir, exist_ok=True)
        pairs = []
        for (name, screen, conf, st), (_, new_img) in zip(FIXTURES, after):
            img = render(old, name, screen, conf, dict(st))
            oled_look(img, a.scale).save(os.path.join(bdir, name + ".png"))
            pairs.append((name, img, new_img))
        contact_sheet([(n, b) for n, b, _ in pairs], os.path.join(bdir, "contact-sheet.png"))
        pairs_sheet(pairs, os.path.join(a.out, "before-after.png"))
        print("wrote %d before screens + before-after.png" % len(pairs))


if __name__ == "__main__":
    main()
