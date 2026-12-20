"""Generate the Pulse Monitor multi-resolution Windows icon.

Usage: python tools/make_icon.py [output.ico]
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

SIZE = 1024
CYAN = (34, 211, 238)
VIOLET = (139, 92, 246)
PINK = (244, 114, 182)


def lerp_color(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def gradient_image(size: int, stops: list[tuple[float, tuple[int, int, int]]], horizontal: bool = False) -> Image.Image:
    """Create an RGB gradient image with multiple color stops."""
    strip = Image.new("RGB", (size, 1))
    pixels = strip.load()
    for x in range(size):
        t = x / max(size - 1, 1)
        for index in range(len(stops) - 1):
            t0, c0 = stops[index]
            t1, c1 = stops[index + 1]
            if t0 <= t <= t1:
                local = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
                pixels[x, 0] = lerp_color(c0, c1, local)
                break
    if horizontal:
        return strip.resize((size, size), Image.Resampling.BILINEAR)
    return strip.resize((size, size), Image.Resampling.BILINEAR).rotate(90, expand=True)


def rounded_mask(size: int, inset: int, radius: int) -> Image.Image:
    scale = 4
    mask = Image.new("L", (size * scale, size * scale), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle(
        (inset * scale, inset * scale, (size - inset) * scale, (size - inset) * scale),
        radius=radius * scale,
        fill=255,
    )
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def draw_polyline(draw: ImageDraw.ImageDraw, points: list[tuple[int, int]], width: int, fill: tuple[int, ...]) -> None:
    radius = width // 2
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        draw.line((x0, y0, x1, y1), fill=fill, width=width)
    for x, y in points:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)


def pulse_points(scale: int) -> list[tuple[int, int]]:
    base = [
        (178, 548),
        (332, 548),
        (401, 398),
        (478, 716),
        (566, 284),
        (652, 548),
        (846, 548),
    ]
    return [(round(x * scale / 1024), round(y * scale / 1024)) for x, y in base]


def render_full(size: int = SIZE) -> Image.Image:
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mask = rounded_mask(size, 44, 236)

    # Deep navy body with a soft vertical gradient.
    body = gradient_image(
        size,
        [(0.0, (20, 30, 68)), (0.45, (11, 17, 42)), (1.0, (6, 9, 24))],
    ).convert("RGBA")
    icon.paste(body, (0, 0), mask)

    # Aurora glow blobs clipped to the tile.
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((40, -90, 520, 430), fill=(*CYAN, 150))
    gd.ellipse((540, 40, 1080, 560), fill=(*VIOLET, 165))
    gd.ellipse((560, 520, 1100, 1080), fill=(*PINK, 120))
    glow = glow.filter(ImageFilter.GaussianBlur(150))
    glow.putalpha(Image.composite(glow.getchannel("A"), Image.new("L", (size, size), 0), mask))
    icon = Image.alpha_composite(icon, glow)

    # Gradient border.
    border_only = ImageChops.subtract(rounded_mask(size, 44, 236), rounded_mask(size, 62, 220))
    border_color = gradient_image(size, [(0.0, (56, 189, 248)), (0.5, (139, 92, 246)), (1.0, (244, 114, 182))], horizontal=True)
    border_layer = border_color.convert("RGBA")
    border_layer.putalpha(border_only.point(lambda value: round(value * 0.62)))
    icon = Image.alpha_composite(icon, border_layer)

    # Circular gauge behind the pulse.
    cx, cy, radius = size // 2, size // 2, 320
    ring_track = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring_track)
    rd.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=(148, 163, 184, 54), width=34)
    icon = Image.alpha_composite(icon, ring_track)

    arc_size = 1024
    arc_mask = Image.new("L", (arc_size, arc_size), 0)
    ad = ImageDraw.Draw(arc_mask)
    start_deg, sweep = 152, 248
    for step in range(0, sweep, 2):
        ad.arc(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            start=start_deg + step,
            end=start_deg + step + 2.6,
            fill=255,
            width=42,
        )
    arc_mask = arc_mask.resize((size, size), Image.Resampling.LANCZOS)
    arc_color = gradient_image(size, [(0.0, CYAN), (0.52, (129, 140, 248)), (1.0, PINK)], horizontal=True).convert("RGBA")
    arc_color.putalpha(arc_mask)
    arc_glow = arc_color.filter(ImageFilter.GaussianBlur(18))
    icon = Image.alpha_composite(icon, arc_glow)
    icon = Image.alpha_composite(icon, arc_color)

    # Pulse waveform with neon glow and gradient.
    points = pulse_points(size)
    stroke = Image.new("L", (size, size), 0)
    draw_polyline(ImageDraw.Draw(stroke), points, 74, (255,))
    wave_color = gradient_image(
        size,
        [(0.0, (103, 232, 249)), (0.42, CYAN), (0.72, (167, 139, 250)), (1.0, (249, 168, 212))],
        horizontal=True,
    ).convert("RGBA")
    wave = wave_color.copy()
    wave.putalpha(stroke)
    glow_mask = stroke.filter(ImageFilter.GaussianBlur(26))
    wave_glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    wave_glow.paste(Image.new("RGBA", (size, size), (139, 92, 246, 190)), (0, 0), glow_mask)
    icon = Image.alpha_composite(icon, wave_glow)
    icon = Image.alpha_composite(icon, wave)

    # Subtle inner top highlight.
    highlight = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hd = ImageDraw.Draw(highlight)
    hd.rounded_rectangle((70, 64, size - 70, 300), radius=200, fill=(255, 255, 255, 14))
    highlight = highlight.filter(ImageFilter.GaussianBlur(26))
    highlight.putalpha(Image.composite(highlight.getchannel("A"), Image.new("L", (size, size), 0), mask))
    icon = Image.alpha_composite(icon, highlight)

    # Final tile mask.
    result = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    result.paste(icon, (0, 0), mask)
    return result


def render_small(size: int) -> Image.Image:
    """Simplified, bolder artwork for 16-32 px frames."""
    scale = 8
    big = size * scale
    icon = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    mask = rounded_mask(big, round(big * 0.035), round(big * 0.23))
    body = gradient_image(big, [(0.0, (22, 32, 74)), (1.0, (7, 10, 26))]).convert("RGBA")
    icon.paste(body, (0, 0), mask)

    glow = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((0, 0, big * 0.6, big * 0.6), fill=(*CYAN, 130))
    gd.ellipse((big * 0.45, big * 0.35, big * 1.05, big * 1.05), fill=(*PINK, 130))
    glow = glow.filter(ImageFilter.GaussianBlur(big * 0.16))
    glow.putalpha(Image.composite(glow.getchannel("A"), Image.new("L", (big, big), 0), mask))
    icon = Image.alpha_composite(icon, glow)

    points = [
        (round(big * 0.10), round(big * 0.55)),
        (round(big * 0.32), round(big * 0.55)),
        (round(big * 0.42), round(big * 0.27)),
        (round(big * 0.53), round(big * 0.76)),
        (round(big * 0.64), round(big * 0.36)),
        (round(big * 0.74), round(big * 0.55)),
        (round(big * 0.90), round(big * 0.55)),
    ]
    stroke = Image.new("L", (big, big), 0)
    draw_polyline(ImageDraw.Draw(stroke), points, round(big * 0.105), (255,))
    wave_color = gradient_image(
        big, [(0.0, (103, 232, 249)), (0.5, CYAN), (1.0, (244, 114, 182))], horizontal=True
    ).convert("RGBA")
    wave = wave_color.copy()
    wave.putalpha(stroke)
    glow_wave = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    glow_wave.paste(Image.new("RGBA", (big, big), (139, 92, 246, 170)), (0, 0), stroke.filter(ImageFilter.GaussianBlur(big * 0.03)))
    icon = Image.alpha_composite(icon, glow_wave)
    icon = Image.alpha_composite(icon, wave)

    result = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    result.paste(icon, (0, 0), mask)
    return result.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "assets" / "pulse.ico"
    output.parent.mkdir(parents=True, exist_ok=True)

    full = render_full()
    frames: list[Image.Image] = []
    for size in (256, 128, 64, 48):
        frames.append(full.resize((size, size), Image.Resampling.LANCZOS))
    for size in (32, 24, 16):
        frames.append(render_small(size))

    largest = frames[0]
    largest.save(output, format="ICO", sizes=[(frame.width, frame.height) for frame in frames], append_images=frames[1:])
    print(f"Wrote {output} ({', '.join(str(frame.width) for frame in frames)} px)")


if __name__ == "__main__":
    main()
