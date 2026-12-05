"""Compare rules and hybrid structured discovery on existing held-out labels."""

import argparse
import json
import tempfile
from pathlib import Path
from time import monotonic

from evaluate import TEST_KEY, challenge_db, score, sqlite_source, timings

from veilix.dataset.generator import column_labels
from veilix.dataset.release import load_bank
from veilix.discovery import ContextProfile, profile
from veilix.er.runtime import LocalRecognizer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--bank", type=Path, default=Path("data/bankbench"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    candidate = json.loads((args.artifact / "validation.json").read_text())
    revision, threshold = candidate["revision"], candidate["threshold"]
    context = ContextProfile(mode="hybrid", revision=revision, threshold=threshold)
    recognizer = LocalRecognizer(args.artifact, revision, threshold)
    recognizer.predict(["Synthetic warmup."])
    with tempfile.TemporaryDirectory(prefix="veilix-er-") as temporary:
        folder = Path(temporary)
        challenge, standard = folder / "challenge.sqlite", folder / "standard.sqlite"
        base_truth = {(item["table"], item["column"]): (item["label"],) for item in column_labels()}
        hard_truth = challenge_db(challenge)
        load_bank(args.bank, "standard", "test", standard)
        result = {"revision": revision, "threshold": threshold, "suites": {}}
        combined = {"rules": {}, "hybrid": {}}
        for name, path, gold in (
            ("standard_test", standard, base_truth),
            ("challenge_test", challenge, hard_truth),
        ):
            modes = {}
            source = sqlite_source(path)
            for mode in ("rules", "hybrid"):
                samples = []
                for _ in range(3):
                    start = monotonic()
                    with source.snapshot() as snapshot:
                        current = profile(
                            snapshot,
                            relationship_key=TEST_KEY,
                            context=context if mode == "hybrid" else None,
                            recognizer=recognizer if mode == "hybrid" else None,
                        )
                    samples.append((monotonic() - start) * 1000)
                if recognizer.state != "ready":
                    raise ValueError("contextual detector did not complete")
                tags = {(item.table, item.column): item.tags for item in current.columns}
                modes[mode] = {**score(gold, tags), **timings(samples)}
                combined[mode].update(tags)
            result["suites"][name] = modes
        result["suites"]["combined"] = {
            mode: score(base_truth | hard_truth, tags) for mode, tags in combined.items()
        }
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
