from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
from pathlib import Path
from statistics import mean
from typing import Any

from .bitmap import BitmapFont, BitmapOracle
from .engine import VISUAL_VARIANT_OPTIONS, fold_visual_variants, transform_text


BENCHMARK_ID = "visual-word-substitution-gate-v2-v3"
DEFAULT_SAFETY_MARGIN = 0.005
THRESHOLD_SOURCE = "evidence/cycle8-gate-v2-confirmation-1200000-n64-2026-08-27/detector-compare.json"
DEFAULT_FONT_SPECS = (
    BitmapFont("DejaVu Sans", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), (12, 16, 24)),
    BitmapFont("DejaVu Serif", Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"), (12, 16, 24)),
    BitmapFont("Liberation Sans", Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"), (12, 16, 24)),
    BitmapFont("Liberation Serif", Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"), (12, 16, 24)),
    BitmapFont("JetBrains Mono", Path("/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf"), (12, 16, 24)),
)
WATERMARK_CONFIG = {
    "ngram_len": 5,
    "keys": (654, 400, 836, 123, 340, 443, 597, 160, 57),
    "context_history_size": 1024,
    "sampling_table_seed": 0,
    "sampling_table_size": 65536,
    "skip_first_ngram_calls": False,
    "debug_mode": False,
}


class ExactScorer:
    def __init__(self) -> None:
        try:
            import tiktoken
        except ImportError as error:
            raise RuntimeError("tiktoken is required for the visual-word benchmark") from error
        from fuckmark.adapters.huggingface_synthid import HuggingFaceSynthIDAdapter, HuggingFaceSynthIDConfig
        from fuckmark.detectors.mean import weighted_mean_score

        self._encoding = tiktoken.get_encoding("r50k_base")
        self._adapter = HuggingFaceSynthIDAdapter.from_torch(HuggingFaceSynthIDConfig.from_mapping(WATERMARK_CONFIG))
        self._weighted_mean_score = weighted_mean_score

    def tokenize(self, text: str) -> tuple[int, ...]:
        return tuple(self._encoding.encode(text))

    def score_tokens(self, token_ids: tuple[int, ...]) -> float:
        signals = self._adapter.signals(token_ids, 50256)
        valid_mask = tuple(left and right for left, right in zip(signals.context_mask, signals.eos_mask))
        return self._weighted_mean_score(signals.g_values, valid_mask)

    def score_text(self, text: str) -> tuple[float, int]:
        token_ids = self.tokenize(text)
        return self.score_tokens(token_ids), len(token_ids)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _statistics(values: list[float]) -> dict[str, float | int]:
    return {
        "count": len(values),
        "min": min(values),
        "max": max(values),
        "mean": mean(values),
    }


def _stored_source_score(scored_rows: list[dict[str, Any]], sample_id: str) -> float:
    rows = [row for row in scored_rows if row["sample_id"] == sample_id]
    if not rows:
        raise ValueError(f"comparison has no scored rows for {sample_id}")
    identity_rows = [row for row in rows if row["arm_id"] == "identity"]
    if identity_rows:
        return float(identity_rows[0]["pristine_score"])
    scores = {float(row["pristine_score"]) for row in rows}
    if len(scores) != 1:
        raise ValueError(f"comparison has no stable pristine source score for {sample_id}")
    return scores.pop()


def _apply_changes(source: str, changes: tuple[dict[str, Any], ...]) -> str:
    output: list[str] = []
    cursor = 0
    for change in changes:
        output.append(source[cursor : change["start"]])
        output.append(change["output"])
        cursor = change["end"]
    output.append(source[cursor:])
    return "".join(output)


def _changed_character_count(changes: tuple[dict[str, Any], ...]) -> int:
    return sum(
        left != right
        for change in changes
        for left, right in zip(change["source"], change["output"])
    )


def _greedy_minimize(
    source: str,
    changes: tuple[dict[str, Any], ...],
    scorer: ExactScorer,
    target_score: float,
) -> tuple[str, tuple[dict[str, Any], ...], float, int]:
    current = tuple(changes)
    evaluations = 0
    while current:
        candidates: list[tuple[tuple[int, int, float], int]] = []
        for index in range(len(current)):
            candidate_changes = current[:index] + current[index + 1 :]
            candidate_text = _apply_changes(source, candidate_changes)
            candidate_score, candidate_tokens = scorer.score_text(candidate_text)
            evaluations += 1
            if candidate_score < target_score:
                objective = (
                    candidate_tokens,
                    _changed_character_count(candidate_changes),
                    candidate_score,
                )
                candidates.append((objective, index))
        if not candidates:
            break
        _, index = min(candidates)
        current = current[:index] + current[index + 1 :]
    output = _apply_changes(source, current)
    score, _ = scorer.score_text(output)
    evaluations += 1
    return output, current, score, evaluations


def _word_variant_outputs(
    word: str,
    oracle: BitmapOracle,
    cache: dict[str, tuple[str, ...]],
) -> tuple[str, ...]:
    cached = cache.get(word)
    if cached is not None:
        return cached
    positions = [
        (index, VISUAL_VARIANT_OPTIONS[character])
        for index, character in enumerate(word)
        if character in VISUAL_VARIANT_OPTIONS
    ]
    variants: list[str] = []
    for choices in itertools.product(*(options for _, options in positions)):
        characters = list(word)
        for (index, _), replacement in zip(positions, choices):
            characters[index] = replacement
        variant = "".join(characters)
        if variant != word and oracle.equivalent(word, variant):
            variants.append(variant)
    cache[word] = tuple(variants)
    return cache[word]


def _optimize_variants(
    source: str,
    changes: tuple[dict[str, Any], ...],
    scorer: ExactScorer,
    target_score: float,
    oracle: BitmapOracle,
    variant_cache: dict[str, tuple[str, ...]],
) -> tuple[tuple[dict[str, Any], ...], float, int]:
    current = tuple(dict(change) for change in changes)
    evaluations = 0
    while True:
        best_score, best_tokens = scorer.score_text(_apply_changes(source, current))
        evaluations += 1
        best_objective = (best_tokens, _changed_character_count(current), best_score)
        best_changes = None
        for index, change in enumerate(current):
            for variant in _word_variant_outputs(change["source"], oracle, variant_cache):
                if variant == change["output"]:
                    continue
                candidate_list = list(current)
                candidate_list[index] = {**change, "output": variant}
                candidate_changes = tuple(candidate_list)
                candidate_score, candidate_tokens = scorer.score_text(_apply_changes(source, candidate_changes))
                evaluations += 1
                if candidate_score >= target_score:
                    continue
                objective = (
                    candidate_tokens,
                    _changed_character_count(candidate_changes),
                    candidate_score,
                )
                if objective < best_objective:
                    best_objective = objective
                    best_changes = candidate_changes
        if best_changes is None:
            return tuple(current), best_score, evaluations
        current = best_changes


def run(
    compare_json: Path,
    *,
    oracle: BitmapOracle | None = None,
    scorer: ExactScorer | None = None,
    safety_margin: float = DEFAULT_SAFETY_MARGIN,
) -> dict[str, Any]:
    payload = json.loads(compare_json.read_text(encoding="utf-8"))
    threshold = float(payload["threshold"])
    if not math.isfinite(safety_margin) or safety_margin < 0 or safety_margin >= threshold:
        raise ValueError("safety_margin must be finite, nonnegative, and below the detector threshold")
    target_score = threshold - safety_margin
    oracle = oracle or BitmapOracle(DEFAULT_FONT_SPECS)
    scorer = scorer or ExactScorer()
    word_cache: dict[str, bool] = {}
    word_variant_cache: dict[str, tuple[str, ...]] = {}

    def word_equivalent(source: str, output: str) -> bool:
        if source not in word_cache:
            word_cache[source] = oracle.equivalent(source, output)
        return word_cache[source]

    rows: list[dict[str, Any]] = []
    baseline_errors: list[float] = []
    minimizer_evaluations = 0
    for sample in payload["samples"]:
        source = sample["text"]
        transform = transform_text(source, word_equivalent)
        dense_output = transform.text
        dense_bitmap_equal = oracle.equivalent(source, dense_output)
        dense_score, dense_tokens = scorer.score_text(dense_output)
        changes = tuple(
            {"start": change.start, "end": change.end, "source": change.source, "output": change.output}
            for change in transform.changes
        )
        output, selected_changes, output_score, evaluations = _greedy_minimize(
            source, changes, scorer, target_score
        )
        for _ in range(8):
            previous_changes = selected_changes
            selected_changes, output_score, variant_evaluations = _optimize_variants(
                source,
                selected_changes,
                scorer,
                target_score,
                oracle,
                word_variant_cache,
            )
            output, selected_changes, output_score, deletion_evaluations = _greedy_minimize(
                source, selected_changes, scorer, target_score
            )
            evaluations += variant_evaluations + deletion_evaluations
            if selected_changes == previous_changes:
                break
        minimizer_evaluations += evaluations
        output_tokens = len(scorer.tokenize(output))
        visual_equal = oracle.equivalent(source, output)
        detected = output_score >= threshold
        folded_output = fold_visual_variants(output)
        folded_score, folded_tokens = scorer.score_text(folded_output)
        stored_score = _stored_source_score(payload["scored_rows"], sample["sample_id"])
        source_score, source_tokens = scorer.score_text(source)
        baseline_errors.append(abs(source_score - stored_score))
        rows.append(
            {
                "sample_id": sample["sample_id"],
                "domain": sample["domain"],
                "label": sample["label"],
                "source_score": source_score,
                "stored_identity_score": stored_score,
                "dense_score": dense_score,
                "dense_detected": dense_score >= threshold,
                "dense_bitmap_equal": dense_bitmap_equal,
                "dense_tokens": dense_tokens,
                "dense_changed_words": transform.eligible_word_count,
                "dense_changed_characters": transform.changed_character_count,
                "output_score": output_score,
                "detected": detected,
                "margin_met": output_score < target_score,
                "bitmap_equal": visual_equal,
                "folded_equals_source": folded_output == source,
                "folded_score": folded_score,
                "folded_detected": folded_score >= threshold,
                "folded_tokens": folded_tokens,
                "source_tokens": source_tokens,
                "output_tokens": output_tokens,
                "changed_words": len(selected_changes),
                "changed_characters": _changed_character_count(selected_changes),
                "changes": selected_changes,
                "output_sha256": _sha256_text(output),
            }
        )

    label_groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        label_groups.setdefault(row["label"], []).append(row)
    summaries = {
        label: {
            "sample_count": len(group),
            "bitmap_equal_count": sum(row["bitmap_equal"] for row in group),
            "below_threshold_count": sum(not row["detected"] for row in group),
            "margin_met_count": sum(row["margin_met"] for row in group),
            "folded_equals_source_count": sum(row["folded_equals_source"] for row in group),
            "folded_detected_count": sum(row["folded_detected"] for row in group),
            "score": _statistics([row["output_score"] for row in group]),
            "folded_score": _statistics([row["folded_score"] for row in group]),
            "dense_score": _statistics([row["dense_score"] for row in group]),
            "source_score": _statistics([row["source_score"] for row in group]),
            "output_tokens": _statistics([row["output_tokens"] for row in group]),
            "dense_tokens": _statistics([row["dense_tokens"] for row in group]),
            "changed_words": _statistics([row["changed_words"] for row in group]),
            "dense_changed_words": _statistics([row["dense_changed_words"] for row in group]),
            "changed_characters": _statistics([row["changed_characters"] for row in group]),
            "dense_changed_characters": _statistics([row["dense_changed_characters"] for row in group]),
        }
        for label, group in sorted(label_groups.items())
    }
    report = {
        "benchmark_id": BENCHMARK_ID,
        "mechanism_id": "word-level-confusable-visual-substitution-v2",
        "appearance_contract": (
            "exact Pillow grayscale bitmap equality under the listed font paths, "
            "sizes, and BASIC layout engine; not a universal claim for every renderer"
        ),
        "watermark_claim_scope": (
            "the transformed text scores below the frozen GPT-2/SynthID Gate v2 "
            "threshold in the raw-detector arm; it does not prove removal under "
            "normalization, token repair, confusable folding, other detectors, or generation-time verification"
        ),
        "source_artifact": str(compare_json),
        "model": payload["model"],
        "model_revision": payload["model_revision"],
        "threshold": threshold,
        "safety_margin": safety_margin,
        "selection_threshold": target_score,
        "font_matrix": [
            {"name": font.name, "path": str(font.path), "sizes": list(font.sizes)}
            for font in DEFAULT_FONT_SPECS
        ],
        "word_cache_size": len(word_cache),
        "word_cache_accepted": sum(word_cache.values()),
        "word_variant_cache_size": len(word_variant_cache),
        "word_variant_candidates": sum(len(variants) for variants in word_variant_cache.values()),
        "baseline_score_max_abs_error": max(baseline_errors, default=0.0),
        "detector_access_used_for_selection": True,
        "minimizer_detector_evaluations": minimizer_evaluations,
        "summaries": summaries,
        "rows": rows,
    }
    canonical_rows = json.dumps(rows, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    report["rows_sha256"] = hashlib.sha256(canonical_rows).hexdigest()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Bitmap-verified visual word substitution benchmark")
    parser.add_argument("--compare-json", type=Path, default=Path(THRESHOLD_SOURCE))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--safety-margin", type=float, default=DEFAULT_SAFETY_MARGIN)
    args = parser.parse_args()
    report = run(args.compare_json, safety_margin=args.safety_margin)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "rows"},
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
