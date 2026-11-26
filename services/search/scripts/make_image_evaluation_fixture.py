"""Generate synthetic development/held-out starter images; no private deck content."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw

CONCEPTS = [
    ("circular", "diagram", ["a blue circular process diagram", "un diagrama de proceso circular azul", "蓝色循环流程图"]),
    ("linear", "diagram", ["a green horizontal process diagram", "un diagrama de proceso horizontal verde", "绿色水平流程图"]),
    ("rising", "chart", ["a bar chart with increasing values", "un gráfico de barras con valores crecientes", "数值递增的柱状图"]),
    ("falling", "chart", ["a bar chart with decreasing values", "un gráfico de barras con valores decrecientes", "数值递减的柱状图"]),
]


def generate(destination: Path) -> None:
    assets, cases = [], []
    for split in ("development", "held_out"):
        for number, (concept, query_type, queries) in enumerate(CONCEPTS, 1):
            offset = 12 if split == "held_out" else 0
            image = Image.new("RGB", (320, 240), "white")
            draw = ImageDraw.Draw(image)
            if concept in ("circular", "linear"):
                centers = [(90 + offset, 65), (230, 120 + offset), (90, 185)] if concept == "circular" else [
                    (55, 120 + offset), (160, 120 + offset), (265, 120 + offset)]
                links = list(zip(centers, centers[1:]))
                if concept == "circular":
                    links.append((centers[-1], centers[0]))
                color = "#2060c0" if concept == "circular" else "#168040"
                for (x, y), (end_x, end_y) in links:
                    draw.line((x, y, end_x, end_y), fill=color, width=6)
                for x, y in centers:
                    draw.ellipse((x - 25, y - 25, x + 25, y + 25), fill=color)
            else:
                values = [45 + offset, 95, 155 - offset]
                if concept == "falling":
                    values.reverse()
                draw.line((30, 20, 30, 210, 300, 210), fill="black", width=3)
                for x, height in zip((65, 145, 225), values, strict=True):
                    draw.rectangle((x, 210 - height, x + 40, 209), fill="#7850b0")
            for scope in ("graphics", "slide_images"):
                path = f"{split}/{scope}/{concept}.png"
                target = destination / path
                target.parent.mkdir(parents=True, exist_ok=True)
                if scope == "slide_images":
                    canvas = Image.new("RGB", (640, 360), "#eeeeee")
                    canvas.paste(image, (160 + offset, 80))
                    ImageDraw.Draw(canvas).text((25, 25), f"Quarterly review {number}", fill="black")
                    canvas.save(target)
                else:
                    image.save(target)
                assets.append({"path": path, "deck": f"synthetic-{split}", "slide": number,
                               "scope": scope, "split": split, "equivalent": f"{split}-{scope}-{concept}"})
                for language, query in zip(("en", "es", "zh"), queries, strict=True):
                    cases.append({"id": f"{split}-{scope}-{concept}-{language}", "query": query,
                                  "language": language, "query_type": query_type, "scope": scope,
                                  "split": split, "relevant": [path]})
    # Source-byte checksums make regeneration and cross-split inspection straightforward.
    checksums = {a["path"]: hashlib.sha256((destination / str(a["path"])).read_bytes()).hexdigest() for a in assets}
    (destination / "suite.json").write_text(json.dumps({"version": 1, "assets": assets, "cases": cases},
                                                      ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (destination / "checksums.json").write_text(json.dumps(checksums, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    generate(parser.parse_args().out)
