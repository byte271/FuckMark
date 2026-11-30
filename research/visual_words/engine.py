from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re


WORD_PATTERN = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*")

VISUAL_VARIANT_OPTIONS = {
    "a": ("а",),
    "e": ("е",),
    "o": ("о", "ο"),
    "p": ("р",),
    "c": ("с",),
    "x": ("х",),
    "j": ("ј",),
    "s": ("ѕ",),
    "A": ("Α",),
    "B": ("В", "Β"),
    "C": ("С",),
    "E": ("Е", "Ε"),
    "H": ("Н", "Η"),
    "I": ("І", "Ι"),
    "J": ("Ј",),
    "K": ("Κ",),
    "M": ("М", "Μ"),
    "N": ("Ν",),
    "O": ("О", "Ο"),
    "P": ("Р", "Ρ"),
    "S": ("Ѕ",),
    "T": ("Т", "Τ"),
    "X": ("Х", "Χ"),
    "Y": ("Υ",),
    "Z": ("Ζ",),
}
VISUAL_VARIANTS = {source: outputs[0] for source, outputs in VISUAL_VARIANT_OPTIONS.items()}


@dataclass(frozen=True, slots=True)
class WordChange:
    start: int
    end: int
    source: str
    output: str


@dataclass(frozen=True, slots=True)
class TransformResult:
    text: str
    changes: tuple[WordChange, ...]
    eligible_word_count: int
    changed_character_count: int

    @property
    def changed(self) -> bool:
        return bool(self.changes)


VISUAL_VARIANT_INVERSE = {
    output: source
    for source, outputs in VISUAL_VARIANT_OPTIONS.items()
    for output in outputs
}


def visual_variant(word: str) -> str:
    return "".join(VISUAL_VARIANTS.get(character, character) for character in word)


def fold_visual_variants(text: str) -> str:
    return "".join(VISUAL_VARIANT_INVERSE.get(character, character) for character in text)


def transform_text(
    text: str,
    is_word_equivalent: Callable[[str, str], bool] | None = None,
) -> TransformResult:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if is_word_equivalent is None:
        is_word_equivalent = lambda source, output: True
    output: list[str] = []
    changes: list[WordChange] = []
    cursor = 0
    for match in WORD_PATTERN.finditer(text):
        source = match.group(0)
        replacement = visual_variant(source)
        output.append(text[cursor : match.start()])
        if replacement != source and is_word_equivalent(source, replacement):
            output.append(replacement)
            changes.append(WordChange(match.start(), match.end(), source, replacement))
        else:
            output.append(source)
        cursor = match.end()
    output.append(text[cursor:])
    transformed = "".join(output)
    changed_characters = sum(
        left != right for change in changes for left, right in zip(change.source, change.output)
    )
    return TransformResult(transformed, tuple(changes), len(changes), changed_characters)
