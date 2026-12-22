"""Generate original Super Logger v11 branding icons and favicons.

Produces:
  - v11/assets/icon.png          (512x512 RGBA PNG)
  - v11/assets/icon.ico          (multi-size ICO: 256, 128, 64, 48, 32, 16)
  - v11/web/static/favicon.ico   (identical multi-size ICO)
  - v11/web/static/icon.png      (192x192 RGBA PNG)
"""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
STATIC_DIR = ROOT / "web" / "static"

SIZE = 1024  # 2x supersampled canvas for crisp anti-aliasing


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _draw_gradient_squircle(size: int, margin: int, radius: int) -> Image.Image:
    """Create a deep obsidian squircle with a smooth vertical emerald-tinted gradient."""
    top_col = (7, 16, 13)     # #07100D
    bot_col = (14, 36, 30)    # #0E241E

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(grad)
    y0, y1 = margin, size - margin
    span = max(1, y1 - y0)
    for y in range(y0, y1 + 1):
        t = (y - y0) / span
        r, g, b = _lerp_color(top_col, bot_col, t)
        draw.line([(margin, y), (size - margin, y)], fill=(r, g, b, 255))

    # Subtle radial emerald glow behind the center emblem
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx, cy = size // 2, size // 2
    gdraw.ellipse((cx - 320, cy - 320, cx + 320, cy + 320), fill=(0, 229, 160, 46))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=95))
    grad = Image.alpha_composite(grad, glow)

    # Mask into rounded square
    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([margin, margin, size - margin, size - margin], radius=radius, fill=255)

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask=mask)
    return out


def _draw_subtle_grid(img: Image.Image, margin: int, radius: int) -> Image.Image:
    """Overlay faint tactical grid lines clipped inside the squircle."""
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    step = 96
    for pos in range(margin + step, img.size[0] - margin, step):
        draw.line([(pos, margin + 24), (pos, img.size[1] - margin - 24)], fill=(0, 229, 160, 14), width=2)
        draw.line([(margin + 24, pos), (img.size[0] - margin - 24, pos)], fill=(0, 229, 160, 14), width=2)

    mask = Image.new("L", img.size, 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle(
        [margin + 12, margin + 12, img.size[0] - margin - 12, img.size[1] - margin - 12],
        radius=max(10, radius - 12),
        fill=255,
    )
    clipped = Image.new("RGBA", img.size, (0, 0, 0, 0))
    clipped.paste(overlay, (0, 0), mask=mask)
    return Image.alpha_composite(img, clipped)


def _draw_gradient_polyline(
    canvas: Image.Image,
    points: list[tuple[float, float]],
    width: int,
    c_start: tuple[int, int, int],
    c_end: tuple[int, int, int],
    glow_radius: int = 0,
) -> Image.Image:
    """Draw a smooth emerald-to-cyan polyline with rounded joints and optional glow."""
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    total_segs = max(1, len(points) - 1)
    r_cap = width // 2

    for i in range(total_segs):
        t0 = i / total_segs
        t1 = (i + 1) / total_segs
        p0 = points[i]
        p1 = points[i + 1]
        steps = max(1, int(math.hypot(p1[0] - p0[0], p1[1] - p0[1]) / 8))
        for s in range(steps):
            u = s / steps
            v = (s + 1) / steps
            x0 = p0[0] + (p1[0] - p0[0]) * u
            y0 = p0[1] + (p1[1] - p0[1]) * u
            x1 = p0[0] + (p1[0] - p0[0]) * v
            y1 = p0[1] + (p1[1] - p0[1]) * v
            col = _lerp_color(c_start, c_end, t0 + (t1 - t0) * u) + (255,)
            draw.line([(x0, y0), (x1, y1)], fill=col, width=width)
            draw.ellipse([x0 - r_cap, y0 - r_cap, x0 + r_cap, y0 + r_cap], fill=col)

    end_p = points[-1]
    end_col = c_end + (255,)
    draw.ellipse([end_p[0] - r_cap, end_p[1] - r_cap, end_p[0] + r_cap, end_p[1] + r_cap], fill=end_col)

    if glow_radius > 0:
        glow = layer.filter(ImageFilter.GaussianBlur(radius=glow_radius))
        canvas = Image.alpha_composite(canvas, glow)
    return Image.alpha_composite(canvas, layer)


def build_master_icon() -> Image.Image:
    margin = 52
    radius = 200
    cx = cy = SIZE // 2

    img = _draw_gradient_squircle(SIZE, margin=margin, radius=radius)
    img = _draw_subtle_grid(img, margin=margin, radius=radius)

    # Outer emerald-cyan border
    border = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border)
    bdraw.rounded_rectangle(
        [margin, margin, SIZE - margin, SIZE - margin],
        radius=radius,
        outline=(0, 229, 160, 225),
        width=18,
    )
    # Subtle inner hairline frame
    bdraw.rounded_rectangle(
        [margin + 28, margin + 28, SIZE - margin - 28, SIZE - margin - 28],
        radius=radius - 26,
        outline=(0, 212, 255, 58),
        width=4,
    )
    img = Image.alpha_composite(img, border)

    # Tactical radar rings
    rings = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(rings)
    rdraw.ellipse([cx - 315, cy - 315, cx + 315, cy + 315], outline=(0, 229, 160, 72), width=6)
    rdraw.ellipse([cx - 245, cy - 245, cx + 245, cy + 245], outline=(0, 212, 255, 118), width=10)
    # Segmented aperture arcs
    rdraw.arc([cx - 348, cy - 348, cx + 348, cy + 348], start=-38, end=38, fill=(0, 255, 168, 220), width=14)
    rdraw.arc([cx - 348, cy - 348, cx + 348, cy + 348], start=142, end=218, fill=(0, 212, 255, 220), width=14)
    rdraw.arc([cx - 348, cy - 348, cx + 348, cy + 348], start=58, end=122, fill=(0, 229, 160, 125), width=8)
    rdraw.arc([cx - 348, cy - 348, cx + 348, cy + 348], start=238, end=302, fill=(0, 229, 160, 125), width=8)

    # Corner viewfinder brackets [ ]
    brk_col = (0, 255, 168, 215)
    brk_w = 14
    brk_len = 66
    bx0, by0 = 180, 180
    bx1, by1 = SIZE - 180, SIZE - 180
    # Top-left
    rdraw.line([(bx0, by0 + brk_len), (bx0, by0), (bx0 + brk_len, by0)], fill=brk_col, width=brk_w, joint="curve")
    # Top-right
    rdraw.line([(bx1 - brk_len, by0), (bx1, by0), (bx1, by0 + brk_len)], fill=(0, 212, 255, 215), width=brk_w, joint="curve")
    # Bottom-left
    rdraw.line([(bx0, by1 - brk_len), (bx0, by1), (bx0 + brk_len, by1)], fill=brk_col, width=brk_w, joint="curve")
    # Bottom-right
    rdraw.line([(bx1 - brk_len, by1), (bx1, by1), (bx1, by1 - brk_len)], fill=(0, 212, 255, 215), width=brk_w, joint="curve")
    img = Image.alpha_composite(img, rings)

    # Geometric telemetry pulse waveform across the center lens
    emerald = (0, 255, 168)   # #00FFA8
    cyan = (0, 212, 255)      # #00D4FF
    wave_pts = [
        (246, cy),
        (366, cy),
        (414, cy - 92),
        (472, cy + 126),
        (536, cy - 172),
        (596, cy + 90),
        (648, cy),
        (778, cy),
    ]
    img = _draw_gradient_polyline(img, wave_pts, width=30, c_start=emerald, c_end=cyan, glow_radius=22)

    # Glowing center lens node on top of the pulse crest baseline
    node_layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ndraw = ImageDraw.Draw(node_layer)
    # Soft outer halo
    ndraw.ellipse([cx - 64, cy - 64, cx + 64, cy + 64], fill=(0, 255, 195, 110))
    node_glow = node_layer.filter(ImageFilter.GaussianBlur(radius=18))
    img = Image.alpha_composite(img, node_glow)

    crisp_node = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(crisp_node)
    cdraw.ellipse([cx - 42, cy - 42, cx + 42, cy + 42], fill=(7, 16, 13, 255), outline=(0, 255, 185, 255), width=12)
    cdraw.ellipse([cx - 16, cy - 16, cx + 16, cy + 16], fill=(225, 255, 248, 255))
    img = Image.alpha_composite(img, crisp_node)

    # Minimal twin status tick marks (subtle "11" motif at bottom center)
    ticks = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(ticks)
    tdraw.rounded_rectangle([cx - 34, 790, cx - 10, 862], radius=8, fill=(0, 255, 168, 235))
    tdraw.rounded_rectangle([cx + 10, 790, cx + 34, 862], radius=8, fill=(0, 212, 255, 235))
    img = Image.alpha_composite(img, ticks)

    return img


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    master = build_master_icon()

    icon_512 = master.resize((512, 512), Image.Resampling.LANCZOS)
    icon_192 = master.resize((192, 192), Image.Resampling.LANCZOS)

    assets_png = ASSETS_DIR / "icon.png"
    assets_ico = ASSETS_DIR / "icon.ico"
    static_ico = STATIC_DIR / "favicon.ico"
    static_png = STATIC_DIR / "icon.png"

    icon_512.save(assets_png, format="PNG")
    icon_192.save(static_png, format="PNG")

    ico_sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    master.save(assets_ico, format="ICO", sizes=ico_sizes)
    master.save(static_ico, format="ICO", sizes=ico_sizes)

    print(f"Generated {assets_png} ({assets_png.stat().st_size} bytes)")
    print(f"Generated {assets_ico} ({assets_ico.stat().st_size} bytes)")
    print(f"Generated {static_ico} ({static_ico.stat().st_size} bytes)")
    print(f"Generated {static_png} ({static_png.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
