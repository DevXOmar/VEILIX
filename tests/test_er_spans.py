import pytest
from hypothesis import given
from hypothesis import strategies as st

from veilix.er.spans import Prediction, decode, encode_document, validate_spans


@given(st.text(alphabet=st.characters(exclude_categories=("Cs", "Cc")), min_size=2))
def test_bio_roundtrip_preserves_python_offsets(text):
    middle = len(text) // 2
    tokens = {(0, middle): ("B-ADDRESS", 0.91), (middle, len(text)): ("I-ADDRESS", 0.88)}
    predictions = decode(tokens)
    assert predictions == [Prediction(0, len(text), "ADDRESS", 0.88)]
    assert text[predictions[0].start : predictions[0].end] == text


def test_annotation_must_fit_completely_in_an_overflow_window():
    def tokenizer(*args, **kwargs):
        return {
            "offset_mapping": [[(0, 0), (0, 2), (2, 4)], [(0, 0), (2, 4), (4, 6)]],
            "input_ids": [[0, 1, 2], [0, 2, 3]],
            "attention_mask": [[1, 1, 1], [1, 1, 1]],
        }

    text = "കേരളം!"
    assert encode_document(tokenizer, text, [{"start": 2, "end": 6, "label": "ADDRESS"}], 3, 1)
    with pytest.raises(ValueError, match="not fully represented"):
        encode_document(tokenizer, text, [{"start": 0, "end": 6, "label": "ADDRESS"}], 3, 1)


def test_annotations_reject_overlap_and_unsupported_classes():
    span = {"start": 0, "end": 2, "label": "ADDRESS"}
    with pytest.raises(ValueError, match="invalid annotation"):
        validate_spans("abcd", [span, {**span, "start": 1, "end": 3}])
    with pytest.raises(ValueError, match="invalid annotation"):
        validate_spans("abcd", [{**span, "label": "IFSC"}])
    assert decode({(0, 2): ("I-EMAIL", 0.9), (2, 4): ("B-OTHER", 0.9)}) == []
