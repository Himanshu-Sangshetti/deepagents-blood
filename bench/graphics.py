#!/usr/bin/env python3
"""The README's pictures, drawn from a saved benchmark run.

    uv run --with playwright --with pillow bench/graphics.py bench/results/NAME.json

Needs a Chromium that Playwright can drive (`playwright install chromium`) and network for the fonts.
"""

import io
import json
import statistics
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ASSETS = Path(__file__).resolve().parent.parent / "docs/assets"

HEAD = """<!doctype html><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Bodoni+Moda:opsz,wght@6..96,500;6..96,600&family=Inter+Tight:wght@500;600&family=Space+Mono&display=block" rel="stylesheet">
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{width:1600px;background:#10080a;color:#fff6f4;font-family:'Inter Tight',sans-serif;overflow:hidden}
.mono{font-family:'Space Mono',monospace;color:#e5b9b5}
.cols{display:flex;padding:60px 0 56px}
.col{flex:1;padding:0 56px}
.col+.col{border-left:2px solid #4a2528}
h2{font-size:54px;font-weight:600;letter-spacing:-1.5px;white-space:nowrap}
.sub{font-size:26px;margin:14px 0 52px}
.row{margin-bottom:40px}
.label{display:flex;justify-content:space-between;align-items:baseline;font-size:36px;font-weight:600;margin-bottom:14px}
.value{font-family:'Space Mono',monospace;font-weight:400;font-size:38px}
.bar{height:34px;position:relative;background:repeating-linear-gradient(90deg,#33191c 0 6px,transparent 6px 9px)}
.fill{position:absolute;inset:0 auto 0 0;background:repeating-linear-gradient(90deg,var(--c) 0 6px,transparent 6px 9px)}
.blood{--c:#ff453c;color:var(--c)}.python{--c:#8f8688;color:#c9c0c2}
.label span:first-child{color:#fff6f4}
.note{font-size:24px;margin-top:6px}
</style>
"""

BANNER = HEAD + """<style>
html{height:580px;overflow:hidden}body{height:580px;text-align:center;background:radial-gradient(ellipse 70% 60% at 50% 62%,#3a0b0d,#10080a 72%)}
h1{font-size:96px;font-weight:600;letter-spacing:-4px;padding-top:42px;line-height:1}
.rule{display:flex;justify-content:center;align-items:center;gap:22px;margin-top:22px;font-family:'Space Mono',monospace;font-size:28px;letter-spacing:14px;color:#ff8a80}
.rule i{width:130px;height:2px;background:#ff453c}
.word{font-family:'Bodoni Moda',serif;font-weight:500;font-size:330px;line-height:1;color:#ff3631;margin-top:4px;text-shadow:0 0 50px #ff36314d}
.mirror{transform:scaleY(-1);margin-top:-118px;opacity:.28;filter:blur(3px);-webkit-mask-image:linear-gradient(0deg,#000 8%,transparent 52%)}
</style>
<h1>Deep Agents</h1><div class="rule"><i></i>REBUILT IN<i></i></div>
<div class="word">BLOOD</div><div class="word mirror">BLOOD</div>"""


def median(data: dict, case: str, side: str, key: str) -> float:
    return statistics.median(sample[key] for sample in data[case][side])


def seconds(ms: float) -> str:
    return f"{ms / 1000:.2f} s" if ms >= 1000 else f"{ms:.0f} ms"


def memory(mb: float) -> str:
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB"


def panel(title: str, subtitle: str, python: float, blood: float, show, note: str, at: float | None = None) -> str:
    rows = ""
    for name, kind, value in (("Blood", "blood", blood), ("Python", "python", python)):
        width, text = value / max(python, blood), show(value)
        if at is not None:
            width = min(at / value, 1.0) * width
            text = show(value) if at >= value else f"{at / 1000:.2f} s"
        rows += (
            f'<div class="row {kind}"><div class="label"><span>{name}</span><span class="value">{text}</span></div>'
            f'<div class="bar"><div class="fill" style="width:{width * 100:.2f}%"></div></div></div>'
        )
    return f'<div class="col"><h2>{title}</h2><div class="sub mono">{subtitle}</div>{rows}<div class="note mono">{note}</div></div>'


def standalone(data: dict) -> str:
    cases = [
        ("One task", "start to exit", "1 agent", "wall_ms", seconds, "one process"),
        ("50 agents", "peak memory, all together", "50 processes", "rss_mb", memory, "50 processes"),
        ("200 tool turns", "start to exit", "200 tool turns", "wall_ms", seconds, "one long run"),
    ]
    cols = "".join(
        panel(title, subtitle, median(data, case, "Python", key), median(data, case, "Blood", key), show, note)
        for title, subtitle, case, key, show, note in cases
    )
    return f'{HEAD}<div class="cols">{cols}</div>'


def replay(data: dict, at: float) -> str:
    case = "200 tool turns"
    python, blood = (median(data, case, side, "wall_ms") for side in ("Python", "Blood"))
    rows = ""
    for name, kind, end in (("Blood", "blood", blood), ("Python", "python", python)):
        state = "done" if at >= end else "running"
        rows += (
            f'<div class="lane {kind}"><div class="who">{name}<small>{state}</small></div>'
            f'<div class="bar"><div class="fill" style="width:{min(at / end, 1) * 100:.2f}%"></div></div>'
            f'<div class="clock">{min(at, end) / 1000:.2f} s</div></div>'
        )
    return f'''{HEAD}<style>
body{{padding:48px 60px 40px}}
h2{{margin-bottom:8px}}
.lane{{display:flex;align-items:center;gap:36px;margin-top:44px}}
.who{{width:200px;font-size:52px;font-weight:600;color:#fff6f4}}
.who small{{display:block;font:24px 'Space Mono',monospace;color:var(--c)}}
.lane .bar{{flex:1;height:76px}}
.clock{{width:300px;text-align:right;font:64px 'Space Mono',monospace;color:var(--c)}}
</style><h2>The same 200 tool turns</h2><div class="sub mono" style="margin-bottom:0">real time, from the median runs, scripted model</div>{rows}'''


def main() -> None:
    data = json.loads(Path(sys.argv[1]).read_text())["samples"]
    ASSETS.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 100})

        def shot(html: str, full_page: bool = True) -> bytes:
            page.set_content(html, wait_until="networkidle")
            page.evaluate("document.fonts.ready")
            return page.screenshot(full_page=full_page)

        for name, html in (("banner", BANNER), ("standalone", standalone(data))):
            page.set_viewport_size({"width": 1600, "height": 580 if name == "banner" else 100})
            (ASSETS / f"{name}.png").write_bytes(shot(html, full_page=name != "banner"))

        page.set_viewport_size({"width": 1600, "height": 100})
        end, step = median(data, "200 tool turns", "Python", "wall_ms"), 100
        times = [0, *range(step, int(end), step), end]
        frames = []
        for at in times:
            image = Image.open(io.BytesIO(shot(replay(data, at)))).convert("RGB")
            frames.append(image.resize((image.width * 5 // 8, image.height * 5 // 8), Image.LANCZOS))
        # One palette for every frame, taken from a frame with both colours in it, or the red washes out.
        palette = frames[len(frames) // 2].quantize(colors=48, method=Image.Quantize.MAXCOVERAGE)
        frames = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
        durations = [step] * (len(frames) - 1) + [3000]
        frames[0].save(ASSETS / "race.gif", save_all=True, append_images=frames[1:], duration=durations, loop=0, optimize=True)
        browser.close()


if __name__ == "__main__":
    main()
