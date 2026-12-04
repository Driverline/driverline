"""A preview picture for the Telegram signal alert (additive, optional).

It draws the same candles, the lines the setup is based on, and the signal candle that the in-app chart shows (signal_chart.py),
as a PNG. It deliberately leaves out entry, stop, target and every price number: opening a setup is what spends the member's
signals allowance, and the alert text never contains the levels for the same reason. The full chart with the levels stays behind
the Open button.

Needs Pillow. If Pillow is not installed, or anything fails, render() returns None and the alert goes out as plain text exactly as
before."""
import asyncio
import io

W, H = 900, 500
BG, PANEL, LINE, TEXT, MUTE = (4, 10, 27), (7, 16, 42), (22, 48, 95), (255, 255, 255), (143, 160, 200)
UP, DOWN, GOLD = (70, 214, 164), (255, 123, 123), (255, 209, 102)
LCOL = {"ema": (180, 156, 255), "ema2": (92, 200, 255), "band": (125, 139, 179)}


def _font(size, bold=False):
    from PIL import ImageFont
    try:
        f = ImageFont.load_default(size)          # Pillow 10.1+: a bundled scalable font, no system fonts needed
        if bold and hasattr(f, "set_variation_by_name"):
            try:
                f.set_variation_by_name("Bold")
            except Exception:
                pass
        return f
    except Exception:
        return ImageFont.load_default()


def draw(v: dict, name: str, style: str):
    """PNG bytes for chart data v (signal_chart.build) or None."""
    from PIL import Image, ImageDraw
    if not v or not v.get("available"):
        return None
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    buy = v["direction"] == "BUY"
    d.text((28, 22), name, fill=TEXT, font=_font(30, True))
    d.text((28, 62), f"{style.capitalize()} setup  ·  {v['setup']}  ·  {v['tf_label']} candles", fill=MUTE, font=_font(21))
    tag = "BUY setup" if buy else "SELL setup"
    tw = d.textlength(tag, font=_font(24, True))
    d.rounded_rectangle((W - 28 - tw - 28, 24, W - 28, 66), 10, outline=UP if buy else DOWN, width=2)
    d.text((W - 28 - tw - 14, 30), tag, fill=UP if buy else DOWN, font=_font(24, True))
    L, R, T, B = 28, W - 28, 100, H - 70
    d.rounded_rectangle((L, T, R, B), 14, fill=PANEL, outline=LINE, width=2)
    cs, n = v["candles"], len(v["candles"])
    vals = [c[2] for c in cs] + [c[3] for c in cs]
    for ln in v["lines"]:
        vals += [p for p in ln["vals"] if p is not None]
    for lv in v["levels"]:
        if lv["kind"] in ("ceiling", "floor"):            # the breakout level is part of the setup, not a trade level
            vals.append(lv["price"])
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad
    pl, pr, pt, pb = L + 16, R - 16, T + 18, B - 18
    step = (pr - pl) / (n + 3)
    y = lambda p: pt + (pb - pt) * (1 - (p - lo) / (hi - lo))
    x = lambda i: pl + step * (i + 0.5)
    for lv in v["levels"]:
        if lv["kind"] in ("ceiling", "floor"):
            yy, dash = y(lv["price"]), 0
            while dash < pr - pl:
                d.line((pl + dash, yy, min(pl + dash + 12, pr), yy), fill=(255, 180, 84) if lv["kind"] == "ceiling" else (92, 200, 255), width=2)
                dash += 20
    for ln in v["lines"]:
        pts = [(x(i), y(p)) for i, p in enumerate(ln["vals"]) if p is not None]
        if len(pts) > 1:
            d.line(pts, fill=LCOL.get(ln["kind"], (200, 200, 200)), width=3, joint="curve")
    bw = max(2, int(step * 0.6))
    for i, c in enumerate(cs):
        k = UP if c[4] >= c[1] else DOWN
        xx = x(i)
        d.line((xx, y(c[2]), xx, y(c[3])), fill=k, width=2)
        top, bot = y(max(c[1], c[4])), y(min(c[1], c[4]))
        d.rectangle((xx - bw / 2, top, xx + bw / 2, max(bot, top + 2)), fill=k if c[4] < c[1] else PANEL, outline=k, width=2)
    m = cs[v["marker"]]
    mx = x(v["marker"])
    my = y(m[3]) + 18 if buy else y(m[2]) - 18
    d.ellipse((mx - 13, my - 13, mx + 13, my + 13), fill=GOLD)
    tri = [(mx, my - 6), (mx - 7, my + 5), (mx + 7, my + 5)] if buy else [(mx, my + 6), (mx - 7, my - 5), (mx + 7, my - 5)]
    d.polygon(tri, fill=PANEL)
    d.text((28, H - 52), "Yellow marker: the signal candle.  Entry, stop and target: open the setup.",
           fill=MUTE, font=_font(19))
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()


def render(sig: dict, name: str):
    """PNG bytes for a signal row, or None (no Pillow, no candles, anything else). Safe to call from a worker thread."""
    try:
        from . import signal_chart
        v = asyncio.run(signal_chart.build(dict(sig)))
        return draw(v, name, sig["style"])
    except Exception as e:
        print(f"[connect-alerts] image skipped: {type(e).__name__}", flush=True)
        return None
