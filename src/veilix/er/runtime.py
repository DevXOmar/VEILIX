"""Bounded local inference. External loaders are used only by training commands."""

import hashlib
import re
from importlib import import_module
from pathlib import Path
from threading import Lock
from typing import Protocol

from veilix.er.spans import LABELS, Prediction, decode

MAX_DOCUMENTS = 64
MAX_CHARS = 4096


class Recognizer(Protocol):
    def predict(self, documents: list[str]) -> list[list[Prediction]]: ...


def validate_inputs(documents: list[str]) -> None:
    if len(documents) > MAX_DOCUMENTS or any(
        not isinstance(text, str) or len(text) > MAX_CHARS for text in documents
    ):
        raise ValueError("contextual input exceeds limits")


def predict_windows(tokenizer, model, documents: list[str], device, length=256, stride=64):
    torch = import_module("torch")

    validate_inputs(documents)
    if not documents:
        return []
    data = tokenizer(
        documents,
        truncation=True,
        max_length=length,
        stride=stride,
        return_overflowing_tokens=True,
        return_offsets_mapping=True,
    )
    collected: list[dict] = [{} for _ in documents]
    offsets = data["offset_mapping"]
    origins = data["overflow_to_sample_mapping"]
    if len(offsets) > 512:
        raise ValueError("contextual window budget exceeded")
    with torch.inference_mode():
        for start in range(0, len(offsets), 8):
            stop = min(start + 8, len(offsets))
            batch = tokenizer.pad(
                [{"input_ids": data["input_ids"][i]} for i in range(start, stop)],
                return_tensors="pt",
            ).to(device)
            probs = model(**batch).logits.float().softmax(dim=-1)
            scores, indices = (tensor.cpu().tolist() for tensor in probs.max(-1))
            for local, index in enumerate(range(start, stop)):
                boundaries = offsets[index]
                doc = collected[origins[index]]
                for pos, (left, right) in enumerate(boundaries):
                    if left >= right:
                        continue
                    margin = min(pos, len(boundaries) - pos - 1)
                    key = (left, right)
                    prior = doc.get(key)
                    if prior is None or margin > prior[0]:
                        doc[key] = (
                            margin,
                            LABELS[int(indices[local][pos])],
                            float(scores[local][pos]),
                        )
    return [decode({key: value[1:] for key, value in doc.items()}) for doc in collected]


class LocalRecognizer:
    def __init__(self, location: Path, revision: str, threshold: float) -> None:
        if not re.fullmatch(r"[a-f0-9]{64}", revision) or not 0.5 <= threshold <= 1:
            raise ValueError("invalid contextual detector configuration")
        self.location = location
        self.revision = revision
        self.threshold = threshold
        self._loaded = None
        self._lock = Lock()
        self.state = "unloaded"

    def load_artifact(self, attention: str | None = None):
        transformers = import_module("transformers")

        if artifact_revision(self.location) != self.revision:
            raise ValueError("contextual artifact revision mismatch")
        # The serialized tokenizer captures normalization and offsets. Use only pinned files.
        tokenizer = transformers.PreTrainedTokenizerFast(
            tokenizer_file=str(self.location / "tokenizer.json"), pad_token="[PAD]"
        )
        model = transformers.AutoModelForTokenClassification.from_pretrained(
            self.location,
            use_safetensors=True,
            attn_implementation=attention,
            local_files_only=True,
            trust_remote_code=False,
        ).eval()
        mapping = model.config.id2label
        if not tokenizer.is_fast or mapping != dict(enumerate(LABELS)):
            raise ValueError("incompatible contextual model")
        return tokenizer, model

    def predict(self, documents: list[str]) -> list[list[Prediction]]:
        validate_inputs(documents)
        if not documents:
            return []
        with self._lock:
            if self.state == "unavailable":
                raise RuntimeError("contextual detector unavailable")
            try:
                if self._loaded is None:
                    self._loaded = self.load_artifact()
                tokenizer, model = self._loaded
                results = predict_windows(tokenizer, model, documents, "cpu")
                self.state = "ready"
                return results
            except Exception:
                self.state = "unavailable"
                raise RuntimeError("contextual detector unavailable") from None


def artifact_revision(location: Path) -> str:
    digest = hashlib.sha256()
    for name in ("config.json", "tokenizer.json", "model.safetensors"):
        with (location / name).open("rb") as file:
            digest.update(name.encode() + hashlib.file_digest(file, "sha256").digest())
    return digest.hexdigest()
