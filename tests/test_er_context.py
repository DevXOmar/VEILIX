from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from veilix.db.source import Scalar
from veilix.discovery import Catalogue, Classification, ContextProfile
from veilix.domain import Action, Kind, Role, Tag
from veilix.er.context import annotate, retain_restriction
from veilix.er.runtime import LocalRecognizer
from veilix.er.spans import Prediction
from veilix.policy import Operation, Policy, Principal, Rule, decide

CONFIG = ContextProfile(mode="hybrid", revision="a" * 64, threshold=0.8)
ENTRY = Classification(
    table="customers",
    column="note",
    tags=(Tag.PUBLIC,),
    kind=Kind.OTHER,
    confidence=0.9,
    evidence=(),
    sample_size=1,
    distinct=1,
    nulls=0,
)
SAMPLE = "A synthetic note with private content"
CATALOGUE = Catalogue(source="bank", schema_version="fixture", columns=(ENTRY,))


class Predictor:
    def __init__(self, found):
        self.found = found
        self.calls = []

    def predict(self, documents: list[str]) -> list[list[Prediction]]:
        self.calls.append(len(documents))
        if self.found is None:
            raise RuntimeError(SAMPLE)
        return [self.found for _ in documents]


def enriched(predictor: Predictor, entry: Classification = ENTRY) -> Classification:
    return annotate(
        CATALOGUE.model_copy(update={"columns": (entry,)}),
        {"customers": {"note": [SAMPLE]}},
        CONFIG,
        predictor,
        {("customers", "note")},
    ).columns[0]


@given(
    action=st.sampled_from(list(Action)),
    computation=st.lists(st.sampled_from(list(Operation)), unique=True).map(tuple),
    role=st.sampled_from(list(Role)),
    tags=st.sampled_from([(Tag.PUBLIC,), (Tag.UNKNOWN,), (Tag.PII,), (Tag.FINANCIAL,)]),
)
def test_context_cannot_grant_actions_or_computation(action, computation, role, tags):
    principal = Principal(id="tester", role=role, purpose="audit-case", sources=("bank",))
    policy = Policy(overrides=(Rule(role=role, action=action, computation=computation),))
    entry = ENTRY.model_copy(update={"tags": tags})
    before = decide(policy, principal, "bank", entry)
    after = decide(
        policy,
        principal,
        "bank",
        enriched(Predictor([Prediction(0, 1, "PERSON_NAME", 0.99)]), entry),
    )
    assert after.action == (Action.DENY if before.action == Action.DENY else Action.REDACT)
    assert set(after.computation) <= set(before.computation)


@pytest.mark.parametrize(
    "predictions",
    [
        None,
        [Prediction(0, 1, "UNSUPPORTED", 1)],
        [Prediction(0, 1, "EMAIL", 0.51)],
        [Prediction(0, 500, "EMAIL", 1)],
        [Prediction(0, 1, "EMAIL", float("nan"))],
    ],
)
def test_context_failures_stay_restricted_without_sample_metadata(predictions):
    result = enriched(Predictor(predictions))
    assert result.review and result.tags == (Tag.UNKNOWN,)
    assert SAMPLE not in result.model_dump_json()
    retained = retain_restriction(ENTRY, result)
    assert retained.tags == result.tags
    assert retained.rule_tags == ENTRY.tags


def test_no_detection_preserves_rules_and_batches_are_bounded():
    assert enriched(Predictor([])) == ENTRY
    columns = tuple(ENTRY.model_copy(update={"column": f"note{i}"}) for i in range(40))
    samples: dict[str, list[Scalar]] = {
        item.column: [f"sample-{index}" for index in range(20)] for item in columns
    }
    predictor = Predictor([])
    result = annotate(
        CATALOGUE.model_copy(update={"columns": columns}),
        {"customers": samples},
        CONFIG,
        predictor,
        {("customers", name) for name in samples},
    )
    assert max(predictor.calls) == 12
    assert sum(predictor.calls) == 256
    assert result.columns[-1].review


def test_missing_artifact_fails_with_sanitized_error(tmp_path: Path):
    detector = LocalRecognizer(tmp_path / "private-model", "a" * 64, 0.8)
    assert detector.state == "unloaded"
    with pytest.raises(ValueError, match="contextual input exceeds limits"):
        detector.predict(["a" * 4097])
    assert detector.predict([]) == []
    assert detector.state == "unloaded"
    with pytest.raises(RuntimeError, match=r"^contextual detector unavailable$"):
        detector.predict([SAMPLE])
    assert detector.state == "unavailable"
