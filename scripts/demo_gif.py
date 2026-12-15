"""Render docs/demo.gif from real cidiet output.

Every frame is drawn from what the commands actually print (captured through
rich with colors), so the GIF can't drift from the tool. Needs Pillow:

    uv pip install pillow && python scripts/demo_gif.py
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from rich.console import Console
from rich.segment import Segment
from rich.terminal_theme import MONOKAI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cidiet import cli  # noqa: E402

COLS, ROWS = 92, 34
FONT_SIZE, LINE = 15, 20
PAD, BAR = 18, 34
BG, FG, PROMPT = (13, 17, 23), (230, 237, 243), (126, 231, 135)
FONTS = Path("/usr/share/fonts/truetype/dejavu")
REGULAR = ImageFont.truetype(str(FONTS / "DejaVuSansMono.ttf"), FONT_SIZE)
BOLD = ImageFont.truetype(str(FONTS / "DejaVuSansMono-Bold.ttf"), FONT_SIZE)
CHAR = REGULAR.getbbox("M")[2]
WIDTH = PAD * 2 + CHAR * COLS
HEIGHT = BAR + PAD * 2 + LINE * ROWS

Cell = tuple[str, tuple[int, int, int], bool]
Row = list[Cell]

# Hold the frame a little longer when one of these first shows up.
BEATS = ("Wasted:", "fixable →", "timeout-minutes: 10")

SCENES = [
    "cidiet waste --load examples/sample-history.json",
    "cidiet check examples/webshop",
    "cidiet fix examples/webshop --load examples/sample-history.json",
]


def capture(command: str) -> list[Row]:
    """Run one cidiet command in-process and return its colored lines."""
    console = Console(
        record=True,
        width=COLS,
        file=io.StringIO(),
        force_terminal=True,
        color_system="truecolor",
        highlight=False,
    )
    cli._console = lambda stream=None: console
    cli.main(command.split()[1:])
    rows: list[Row] = []
    for line in Segment.split_and_crop_lines(console._record_buffer, COLS, pad=False):
        row: Row = []
        for segment in line:
            style = segment.style
            color, bold = FG, False
            if style is not None:
                if style.color is not None:
                    color = tuple(style.color.get_truecolor(MONOKAI))
                bold = bool(style.bold)
                if style.dim:
                    color = tuple((c + b) // 2 for c, b in zip(color, BG, strict=True))
            row.append((segment.text, color, bold))
        rows.append(row)
    while rows and not "".join(t for t, _, _ in rows[-1]).strip():
        rows.pop()
    return rows


def prompt(text: str) -> Row:
    return [("$ ", PROMPT, True), (text, FG, False)]


def draw(lines: list[Row]) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    pen = ImageDraw.Draw(image)
    pen.rectangle([0, 0, WIDTH, BAR], fill=(22, 27, 34))
    for i, dot in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        x = PAD + i * 20
        pen.ellipse([x, 11, x + 12, 23], fill=dot)
    pen.text((WIDTH // 2, BAR // 2), "cidiet", fill=(139, 148, 158), font=REGULAR, anchor="mm")
    for y, row in enumerate(lines[-ROWS:]):
        x = PAD
        top = BAR + PAD + y * LINE
        for text, color, bold in row:
            pen.text((x, top), text, fill=color, font=BOLD if bold else REGULAR)
            x += CHAR * len(text)
    return image


def frames() -> list[tuple[Image.Image, int]]:
    out: list[tuple[Image.Image, int]] = []
    for command in SCENES:
        screen: list[Row] = []
        out.append((draw(screen + [prompt("")]), 500))
        for end in range(2, len(command) + 2, 3):
            out.append((draw(screen + [prompt(command[:end])]), 45))
        out.append((draw(screen + [prompt(command)]), 400))
        screen.append(prompt(command))
        rows = capture(command)
        for start in range(0, len(rows), 3):
            chunk = rows[start : start + 3]
            screen.extend(chunk)
            text = "".join(t for row in chunk for t, _, _ in row)
            out.append((draw(screen), 2600 if any(b in text for b in BEATS) else 110))
        out[-1] = (out[-1][0], 4200)
    return out


def main() -> None:
    target = ROOT / "docs" / "demo.gif"
    target.parent.mkdir(exist_ok=True)
    images, durations = zip(*frames(), strict=True)
    holds = [im for im, ms in zip(images, durations, strict=True) if ms > 1000]
    sheet = Image.new("RGB", (WIDTH, HEIGHT * len(holds)))
    for i, im in enumerate(holds):
        sheet.paste(im, (0, i * HEIGHT))
    palette = sheet.quantize(colors=128, method=Image.Quantize.MEDIANCUT)
    quantized = [im.quantize(palette=palette, dither=Image.Dither.NONE) for im in images]
    quantized[0].save(
        target,
        save_all=True,
        append_images=quantized[1:],
        duration=list(durations),
        loop=0,
        optimize=True,
        disposal=1,
    )
    size = target.stat().st_size // 1024
    print(f"wrote {target.relative_to(ROOT)}: {len(images)} frames, {size} KB")


if __name__ == "__main__":
    main()
