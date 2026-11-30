from __future__ import annotations

import json

from research.visual_words.benchmark import _greedy_minimize, _optimize_variants, _stored_source_score, run
from research.visual_words.engine import fold_visual_variants, transform_text, visual_variant


def test_visual_variant_maps_only_verified_pairs() -> None:
    assert visual_variant("Watermark can preserve access") == "Wаtеrmаrk саn рrеѕеrvе ассеѕѕ"


def test_transform_applies_only_oracle_accepted_words() -> None:
    accepted = {"access": "ассеѕѕ", "machine": "mасhinе"}

    result = transform_text("access. machine text", lambda source, output: accepted.get(source) == output)

    assert result.text == "ассеѕѕ. mасhinе text"
    assert result.eligible_word_count == 2
    assert result.changed_character_count == 9
    assert tuple(change.source for change in result.changes) == ("access", "machine")


def test_transform_preserves_rejected_words_and_punctuation() -> None:
    result = transform_text("quick, text!", lambda _source, _output: False)

    assert result.text == "quick, text!"
    assert not result.changed


def test_contraction_is_one_word_candidate() -> None:
    result = transform_text("you're ready", lambda _source, _output: True)

    assert tuple(change.source for change in result.changes) == ("you're", "ready")
    assert result.text.startswith("yоu'rе")


def test_transform_rejects_non_string_input() -> None:
    try:
        transform_text(123)
    except TypeError as error:
        assert str(error) == "text must be a string"
    else:
        raise AssertionError("non-string input was accepted")


def test_fold_visual_variants_reverses_transformed_alphabet() -> None:
    result = transform_text("Watermark can preserve access")

    assert fold_visual_variants(result.text) == "Watermark can preserve access"
    assert fold_visual_variants("Α Β ο Ο") == "A B o O"


def test_stored_source_score_accepts_repeated_cycle7_pristine_score() -> None:
    rows = [
        {"sample_id": "sample", "arm_id": "cycle7_durable", "pristine_score": 0.5},
        {"sample_id": "sample", "arm_id": "cycle7_combined", "pristine_score": 0.5},
    ]

    assert _stored_source_score(rows, "sample") == 0.5


def test_stored_source_score_rejects_inconsistent_non_identity_rows() -> None:
    rows = [
        {"sample_id": "sample", "arm_id": "one", "pristine_score": 0.5},
        {"sample_id": "sample", "arm_id": "two", "pristine_score": 0.6},
    ]

    try:
        _stored_source_score(rows, "sample")
    except ValueError as error:
        assert "no stable pristine source score" in str(error)
    else:
        raise AssertionError("inconsistent pristine scores were accepted")


def test_greedy_minimize_prefers_lower_token_output_inside_margin() -> None:
    class Scorer:
        scores = {"X Y": 0.1, "a Y": 0.2, "X b": 0.3, "a b": 0.9}
        tokens = {"X Y": 8, "a Y": 10, "X b": 5, "a b": 4}

        def score_text(self, text: str) -> tuple[float, int]:
            return self.scores[text], self.tokens[text]

    changes = (
        {"start": 0, "end": 1, "source": "a", "output": "X"},
        {"start": 2, "end": 3, "source": "b", "output": "Y"},
    )

    output, selected, score, evaluations = _greedy_minimize("a b", changes, Scorer(), 0.5)

    assert output == "X b"
    assert selected == (changes[0],)
    assert score == 0.3
    assert evaluations == 4


def test_variant_optimizer_prefers_bitmap_equal_lower_score_variant() -> None:
    class Oracle:
        def equivalent(self, _source: str, _output: str) -> bool:
            return True

    class Scorer:
        scores = {"a o": 0.8, "a о": 0.4, "a ο": 0.1}

        def score_text(self, text: str) -> tuple[float, int]:
            return self.scores[text], len(text)

    changes = ({"start": 2, "end": 3, "source": "o", "output": "о"},)

    selected, score, evaluations = _optimize_variants("a o", changes, Scorer(), 0.5, Oracle(), {})

    assert selected[0]["output"] == "ο"
    assert score == 0.1
    assert evaluations == 4


def test_run_marks_margin_misses(tmp_path) -> None:
    payload = {
        "threshold": 0.6,
        "model": "model",
        "model_revision": "revision",
        "samples": [{"sample_id": "sample", "domain": "domain", "label": "watermarked", "text": "access"}],
        "scored_rows": [{"sample_id": "sample", "arm_id": "identity", "pristine_score": 0.55}],
    }
    path = tmp_path / "compare.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    class Oracle:
        def equivalent(self, _source: str, _output: str) -> bool:
            return True

    class Scorer:
        def tokenize(self, text: str) -> tuple[int, ...]:
            return tuple(text.encode("utf-8"))

        def score_text(self, text: str) -> tuple[float, int]:
            return 0.55, len(self.tokenize(text))

    report = run(path, oracle=Oracle(), scorer=Scorer(), safety_margin=0.1)

    assert report["rows"][0]["margin_met"] is False
    assert report["summaries"]["watermarked"]["margin_met_count"] == 0


def test_run_rejects_nan_safety_margin(tmp_path) -> None:
    path = tmp_path / "compare.json"
    path.write_text(json.dumps({"threshold": 0.6, "samples": [], "scored_rows": []}), encoding="utf-8")

    try:
        run(path, safety_margin=float("nan"))
    except ValueError as error:
        assert "finite" in str(error)
    else:
        raise AssertionError("NaN safety margin was accepted")
