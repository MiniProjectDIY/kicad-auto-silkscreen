"""Draw the plugin's icons: "R?" above a chip resistor, or above a symbol for the action.

    python tools/make_icons.py        # writes src/icon-*.png; needs Pillow

    icon            "Auto-place references"
    icon-menu       toolbar button, with an arrow for the menu
    icon-restore    "Show hidden references"; not an arrow, which would look like undo
    icon-cfg        settings
    icon-64         Plugin and Content Manager. There is only one image for both themes, hence the background

All but the last come in 24 and 48 px, and as <name>-dark for dark themes. The PNG
files are in git, so this is only needed to change them.
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

SRC = Path(__file__).resolve().parent.parent / "src"
OVERSAMPLING = 16

GOLD = (212, 160, 74)
THEMES = {"": {"ink": (40, 40, 40), "body": (70, 70, 74), "gear": (95, 95, 100), "eye": (40, 110, 210)},
          "-dark": {"ink": (240, 240, 240), "body": (150, 150, 155), "gear": (175, 175, 182), "eye": (95, 165, 255)}}
BOARD = (22, 110, 68)


class Canvas:
    """Coordinates are on a 24 x 24 grid whatever the size of the image."""

    def __init__(self, px: int):
        self.px, self.unit = px, px / 24 * OVERSAMPLING
        self.scale, self.dx, self.dy = 1.0, 0.0, 0.0
        self.image = Image.new("RGBA", (px * OVERSAMPLING,) * 2, (0, 0, 0, 0))
        self.draw = ImageDraw.Draw(self.image)

    def at(self, x, y):
        return (x * self.scale + self.dx) * self.unit, (y * self.scale + self.dy) * self.unit

    def rect(self, x0, y0, x1, y1, color, radius=0.0):
        """Snapped to whole pixels, so that edges are sharp."""
        a, b, c, d = (round(v / OVERSAMPLING) * OVERSAMPLING for v in (*self.at(x0, y0), *self.at(x1, y1)))
        self.draw.rounded_rectangle((a, b, c - 1, d - 1), radius * self.scale * self.unit, fill=color)

    def line(self, points, width, color):
        q, w = [self.at(*p) for p in points], width * self.scale * self.unit
        self.draw.line(q, fill=color, width=round(w), joint="curve")
        for x, y in (q[0], q[-1]):
            self.draw.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=color)

    def polygon(self, points, color):
        self.draw.polygon([self.at(*p) for p in points], fill=color)

    def save(self, name: str):
        self.image.resize((self.px, self.px), Image.BOX).save(SRC / f"{name}-{self.px}.png", optimize=True)


def on_circle(cx, cy, r, degrees):
    return cx + r * math.cos(math.radians(degrees)), cy + r * math.sin(math.radians(degrees))


def arc(cx, cy, r, start, end, n=40):
    return [on_circle(cx, cy, r, start + (end - start) * i / n) for i in range(n + 1)]


def reference(c: Canvas, color, x=3.0, y=1.0):
    """R? in the manner of KiCad's stroke font, 18 wide and 12 high."""
    r, top, middle, bottom = 2.75, y + 1, y + 6.5, y + 11
    c.line([(x + 1, bottom), (x + 1, top), (x + 4.5, top)] + arc(x + 4.5, top + r, r, -90, 90) + [(x + 1, middle)],
           2, color)
    c.line([(x + 4.2, middle), (x + 7.2, bottom)], 2, color)
    q = x + 14.25
    c.line(arc(q, top + r, r, -180, 40) + [(q, y + 7), (q, y + 7.9)], 2, color)
    c.rect(q - 1, y + 10, q + 1, y + 12, color)


def resistor(c: Canvas, body, metal, x0=2.0, x1=22.0, end=5.0, y0=15.0, y1=22.0):
    c.rect(x0 + 1, y0, x1 - 1, y1, body)
    c.rect(x0, y0, x0 + end, y1, metal)
    c.rect(x1 - end, y0, x1, y1, metal)


def eye(c: Canvas, color, cx=12.0, cy=19.0, width=20.0, height=9.0):
    r = (width ** 2 / 4 + height ** 2 / 4) / height           # two arcs that meet in the corners
    a = math.degrees(math.asin(width / 2 / r))
    c.polygon(arc(cx, cy - height / 2 + r, r, -90 - a, -90 + a) + arc(cx, cy + height / 2 - r, r, 90 - a, 90 + a), color)
    for radius, fill in ((3.1, (0, 0, 0, 0)), (1.7, color)):
        c.draw.ellipse((*c.at(cx - radius, cy - radius), *c.at(cx + radius, cy + radius)), fill=fill)


def gear(c: Canvas, color, cx=12.0, cy=18.6, r=5.4, teeth=8):
    step, inner, outline = 360 / teeth, r * 0.74, []
    for i in range(teeth):
        for angle, radius in ((-13, r), (13, r), (17, inner), (step - 17, inner)):
            outline.append(on_circle(cx, cy, radius, step * i + angle))
    c.polygon(outline, color)
    hole = r * 0.34
    c.draw.ellipse((*c.at(cx - hole, cy - hole), *c.at(cx + hole, cy + hole)), fill=(0, 0, 0, 0))


def main() -> None:
    for theme, color in THEMES.items():
        for px in (24, 48):
            c = Canvas(px)
            reference(c, color["ink"])
            resistor(c, color["body"], GOLD)
            c.save(f"icon{theme}")

            c = Canvas(px)
            reference(c, color["ink"], x=1.0)
            resistor(c, color["body"], GOLD, x0=1, x1=16, end=4)
            c.polygon([(17, 17), (24, 17), (20.5, 21)], color["ink"])
            c.save(f"icon-menu{theme}")

            c = Canvas(px)
            reference(c, color["ink"])
            eye(c, color["eye"])
            c.save(f"icon-restore{theme}")

            c = Canvas(px)
            reference(c, color["ink"])
            gear(c, color["gear"])
            c.save(f"icon-cfg{theme}")

    c = Canvas(64)
    c.rect(0, 0, 24, 24, BOARD, radius=3.5)
    c.scale, c.dx, c.dy = 0.86, 1.68, 1.9
    reference(c, (255, 255, 255))
    resistor(c, (28, 28, 30), (222, 190, 120))
    c.save("icon")


if __name__ == "__main__":
    main()
