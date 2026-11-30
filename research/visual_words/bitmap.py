from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class BitmapFont:
    name: str
    path: Path
    sizes: tuple[int, ...]


class BitmapOracle:

    def __init__(self, fonts: tuple[BitmapFont, ...]) -> None:
        try:
            from PIL import ImageFont
        except ImportError as error:
            raise RuntimeError("Pillow is required for the visual bitmap benchmark") from error
        self._renderers = tuple(
            (font.name, size, ImageFont.truetype(str(font.path), size, layout_engine=ImageFont.Layout.BASIC))
            for font in fonts
            for size in font.sizes
        )
        self._cache: dict[tuple[str, str], bool] = {}

    def equivalent(self, source: str, output: str) -> bool:
        key = (source, output)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        for _, _, renderer in self._renderers:
            left = renderer.getmask(source, mode="L")
            right = renderer.getmask(output, mode="L")
            if left.size != right.size or bytes(left) != bytes(right):
                self._cache[key] = False
                return False
        self._cache[key] = True
        return True
