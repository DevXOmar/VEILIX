"""Fine-tune and evaluate a single-device token classification checkpoint."""

import argparse
import json
import math
import platform
import time
from importlib import import_module
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from veilix.er.metrics import choose_threshold, evaluate
from veilix.er.runtime import artifact_revision, predict_windows
from veilix.er.spans import LABELS, encode_document


def main() -> None:
    torch = import_module("torch")
    accelerate = import_module("accelerate")
    transformers = import_module("transformers")
    data: Any = import_module("torch.utils.data")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--config", type=Path, default=Path("configs/veilix-er.json"))
    parser.add_argument("--base-dir", type=Path)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--require-cuda", action="store_true")
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text())
    if args.require_cuda and not torch.cuda.is_available():
        raise RuntimeError("CUDA accelerator required")
    if args.pilot and not torch.cuda.is_available():
        torch.set_num_threads(4)
    accelerator = accelerate.Accelerator(
        gradient_accumulation_steps=cfg["accumulation"],
        mixed_precision="fp16" if torch.cuda.is_available() else "no",
    )
    if accelerator.num_processes != 1:
        raise RuntimeError("single-device training required")
    import_module("accelerate.utils").set_seed(cfg["seed"])
    revision = None if args.base_dir else cfg["base_revision"]
    base = str(args.base_dir or cfg["base"])
    tokenizer: Any = transformers.AutoTokenizer.from_pretrained(
        base,
        use_fast=True,
        revision=revision,
        trust_remote_code=False,
        local_files_only=bool(args.base_dir),
    )
    if not tokenizer.is_fast:
        raise ValueError("fast tokenizer required")
    model = transformers.AutoModelForTokenClassification.from_pretrained(
        base,
        use_safetensors=True,
        num_labels=len(LABELS),
        id2label=dict(enumerate(LABELS)),
        label2id={label: i for i, label in enumerate(LABELS)},
        revision=revision,
        trust_remote_code=False,
        local_files_only=bool(args.base_dir),
        attn_implementation="eager" if accelerator.device.type == "mps" else None,
    )
    if args.pilot:
        for param in model.base_model.parameters():
            param.requires_grad_(False)
    epochs = 3 if args.pilot else cfg["epochs"]
    print(f"device={accelerator.device} torch={torch.__version__} pilot={args.pilot}", flush=True)
    started = time.monotonic()
    from datasets import Dataset

    train = Dataset.from_parquet(str(args.corpus / "train.parquet"))
    validation = pq.read_table(args.corpus / "validation.parquet").to_pylist()
    fingerprints = json.loads((args.corpus / "manifest.json").read_text())
    preprocessed = []
    for row in train:
        preprocessed.extend(
            encode_document(
                tokenizer,
                row["text"],
                row["entities"],
                cfg["length"],
                cfg["stride"],
            )
        )
    for row in validation:
        encode_document(tokenizer, row["text"], row["entities"], cfg["length"], cfg["stride"])
    loader = data.DataLoader(
        preprocessed,
        shuffle=True,
        batch_size=cfg["batch"],
        collate_fn=transformers.DataCollatorForTokenClassification(tokenizer),
    )
    optimizer = torch.optim.AdamW(
        (parameter for parameter in model.parameters() if parameter.requires_grad),
        lr=0.001 if args.pilot else cfg["learning_rate"],
        weight_decay=cfg["weight_decay"],
    )
    steps = math.ceil(len(loader) / cfg["accumulation"]) * epochs
    scheduler = transformers.get_linear_schedule_with_warmup(
        optimizer, int(steps * cfg["warmup_ratio"]), steps
    )
    model, optimizer, loader, scheduler = accelerator.prepare(model, optimizer, loader, scheduler)
    best, history, begin, best_index = -1.0, [], 0, -1
    checkpoint = args.output / "resume"
    if args.resume:
        state = json.loads((checkpoint / "run.json").read_text())
        if (
            state["config"] != cfg
            or state["corpus"] != fingerprints
            or state["pilot"] != args.pilot
        ):
            raise ValueError("resume run configuration mismatch")
        accelerator.load_state(str(checkpoint))
        best, history, begin, best_index = (
            state["best"],
            state["history"],
            len(state["history"]),
            state["best_index"],
        )
    args.output.mkdir(parents=True, exist_ok=True)
    for epoch in range(begin, epochs):
        model.train()
        loss_sum, norm, updates = 0.0, 0.0, 0
        for batch in loader:
            with accelerator.accumulate(model):
                loss = model(**batch).loss
                if not torch.isfinite(loss):
                    raise RuntimeError("nonfinite training loss")
                accelerator.backward(loss)
                if accelerator.sync_gradients:
                    measure = accelerator.clip_grad_norm_(model.parameters(), 1.0)
                    if not torch.isfinite(measure):
                        raise RuntimeError("nonfinite training gradient")
                    norm += float(measure)
                    updates += 1
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad()
            loss_sum += float(loss.detach())
        model.eval()
        predictions = []
        for start in range(0, len(validation), 32):
            predictions.extend(
                predict_windows(
                    tokenizer,
                    model,
                    [r["text"] for r in validation[start : start + 32]],
                    accelerator.device,
                )
            )
        threshold, scores = choose_threshold(validation, predictions)
        f1 = scores["micro"]["f1"]
        entry = {
            "epoch": epoch + 1,
            "loss": loss_sum / len(loader),
            "validation_f1": f1,
            "mean_gradient_norm": norm / updates,
            "threshold": threshold,
        }
        history.append(entry)
        print(json.dumps(entry), flush=True)
        if f1 > best:
            best, best_index = f1, epoch
            folder = args.output / "best"
            accelerator.unwrap_model(model).save_pretrained(folder, safe_serialization=True)
            tokenizer.save_pretrained(folder)
            (folder / "validation.json").write_text(
                json.dumps(
                    {
                        "threshold": threshold,
                        "metrics": scores,
                        "revision": artifact_revision(folder),
                    },
                    indent=2,
                )
                + "\n"
            )
        accelerator.save_state(str(checkpoint), safe_serialization=True)
        (checkpoint / "run.json").write_text(
            json.dumps(
                {
                    "config": cfg,
                    "corpus": fingerprints,
                    "pilot": args.pilot,
                    "history": history,
                    "best": best,
                    "best_index": best_index,
                },
                indent=2,
            )
        )
        if epoch - best_index >= cfg["stop_patience"]:
            break
    folder = args.output / "best"
    validation_report = json.loads((folder / "validation.json").read_text())
    model = (
        transformers.AutoModelForTokenClassification.from_pretrained(
            folder,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
        )
        .to(accelerator.device)
        .eval()
    )
    test = pq.read_table(args.corpus / "test.parquet").to_pylist()
    predictions = []
    for row in test:
        encode_document(tokenizer, row["text"], row["entities"], cfg["length"], cfg["stride"])
    for start in range(0, len(test), 32):
        predictions.extend(
            predict_windows(
                tokenizer,
                model,
                [r["text"] for r in test[start : start + 32]],
                accelerator.device,
            )
        )
    from veilix.entities import detect_entities

    def baseline(text):
        return detect_entities(text)

    threshold = validation_report["threshold"]
    output = {
        "device": str(accelerator.device),
        "platform": platform.platform(),
        "torch": torch.__version__,
        "seconds_this_run": time.monotonic() - started,
        "train_sequences": len(preprocessed),
        "pilot": args.pilot,
        "history": history,
        "config": cfg,
        "corpus": fingerprints,
        "validation": validation_report,
        "test": {
            "rules": evaluate(test, [[] for _ in test], 1, baseline),
            "model": evaluate(test, predictions, threshold),
            "hybrid": evaluate(test, predictions, threshold, baseline),
        },
    }
    (args.output / "evaluation.json").write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
