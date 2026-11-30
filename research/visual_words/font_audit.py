from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .benchmark import _apply_changes


AUDIT_ID = "visual-word-extended-font-bitmap-audit-v1"
FONT_ROOTS = (
    Path("/usr/share/fonts"),
    Path("/usr/share/texlive"),
    Path("/usr/share/texmf"),
    Path("/usr/local/share/fonts"),
    Path.home() / ".fonts",
    Path.home() / ".local/share/fonts",
)
FONT_SIZES = (12, 16, 24)


def _font_paths(font_roots: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(
        path
        for root in font_roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix.lower() in {".ttf", ".otf"}
    )


def run(results_json: Path, compare_json: Path, font_roots: tuple[Path, ...] = FONT_ROOTS) -> dict[str, Any]:
    results = json.loads(results_json.read_text(encoding="utf-8"))
    comparison = json.loads(compare_json.read_text(encoding="utf-8"))
    sources = {sample["sample_id"]: sample["text"] for sample in comparison["samples"]}
    outputs = {
        row["sample_id"]: _apply_changes(sources[row["sample_id"]], tuple(row["changes"]))
        for row in results["rows"]
    }
    try:
        from PIL import ImageFont
    except ImportError as error:
        raise RuntimeError("Pillow is required for the visual font audit") from error

    font_rows: list[dict[str, Any]] = []
    comparison_count = len(sources) * len(FONT_SIZES)
    for path in _font_paths(font_roots):
        equal_count = 0
        status = "ok"
        try:
            renderers = [
                ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
                for size in FONT_SIZES
            ]
        except Exception:
            status = "failed_to_load"
            renderers = []
        for renderer in renderers:
            for sample_id, source in sources.items():
                left = renderer.getmask(source, mode="L")
                right = renderer.getmask(outputs[sample_id], mode="L")
                equal_count += left.size == right.size and bytes(left) == bytes(right)
        font_rows.append(
            {
                "name": path.name,
                "path": str(path),
                "status": status,
                "comparison_count": comparison_count if renderers else 0,
                "equal_count": equal_count,
            }
        )

    loaded = [row for row in font_rows if row["status"] == "ok"]
    return {
        "audit_id": AUDIT_ID,
        "benchmark_id": results["benchmark_id"],
        "font_roots": [str(root) for root in font_roots],
        "sizes": list(FONT_SIZES),
        "sample_count": len(sources),
        "font_count": len(font_rows),
        "loaded_font_count": len(loaded),
        "all_equal_font_count": sum(row["equal_count"] == row["comparison_count"] for row in loaded),
        "comparisons_per_font": comparison_count,
        "failed_font_count": len(font_rows) - len(loaded),
        "all_fonts_equal": bool(font_rows) and len(loaded) == len(font_rows) and all(
            row["equal_count"] == row["comparison_count"] for row in loaded
        ),
        "fonts": font_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("research/visual_words/results.json"))
    parser.add_argument(
        "--compare-json",
        type=Path,
        default=Path("evidence/cycle8-gate-v2-confirmation-1200000-n64-2026-08-27/detector-compare.json"),
    )
    parser.add_argument("--font-root", type=Path, action="append", default=None)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run(args.results, args.compare_json, tuple(args.font_root) if args.font_root else FONT_ROOTS)
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
