"""Generate a private Kaggle notebook from the same checked-in training sources."""

import argparse
import base64
import io
import json
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    "src/veilix/__init__.py",
    "src/veilix/domain.py",
    "src/veilix/entities.py",
    "src/veilix/discovery.py",
    "src/veilix/config.py",
    "src/veilix/db/__init__.py",
    "src/veilix/db/models.py",
    "src/veilix/db/source.py",
    "configs/veilix-er.json",
    "docs/bankbench/sources.json",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--kernel", required=True, help="Kaggle owner/slug")
    parser.add_argument("--documents", type=int, default=120_000)
    args = parser.parse_args()
    versions = {
        pkg["name"]: pkg["version"]
        for pkg in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    }
    requirements = [
        f"{package}=={versions[package]}"
        for package in (
            "accelerate",
            "datasets",
            "huggingface-hub",
            "pyarrow",
            "pydantic-settings",
            "safetensors",
            "sqlalchemy",
            "transformers",
        )
    ]
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in (
            *SOURCES,
            *sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "src/veilix/er").glob("*.py")),
        ):
            archive.write(ROOT / path, path)
    blob = base64.b64encode(payload.getvalue()).decode("ascii")
    code = f"""import base64, io, os, subprocess, sys, zipfile
from pathlib import Path

work = Path('/kaggle/working/veilix-er')
work.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(io.BytesIO(base64.b64decode({blob!r}))) as bundle:
    bundle.extractall(work)
os.chdir(work)
os.environ['PYTHONPATH'] = str(work / 'src')
os.environ['CUDA_VISIBLE_DEVICES'] = '0'
os.environ['HF_HUB_DISABLE_PROGRESS_BARS'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'
import torch
assert torch.cuda.is_available(), 'A Kaggle GPU accelerator is required'
print(torch.__version__, torch.version.cuda, torch.cuda.get_device_name(0))

def run(*args):
    subprocess.run([sys.executable, *args], check=True)

run('-m', 'pip', 'install', '--quiet', *{requirements!r})
corpus = 'corpus'
if not Path(corpus, 'manifest.json').exists():
    run('-m', 'veilix.er.prepare', '--download', '--bank', 'source', '--output', corpus,
        '--train-documents', '{args.documents}')
# To resume, mount the saved run and copy its best/ and resume/ directories here.
args = ['--resume'] if Path('checkpoint/resume/run.json').exists() else []
run('-m', 'veilix.er.train', corpus, 'checkpoint', '--require-cuda', *args)
run('-m', 'veilix.er.evaluate', 'checkpoint/best', '--corpus', corpus,
    '--external', '--device', 'cuda', '--output', 'checkpoint/paired.json')
"""
    notebook = {
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    "# VEILIX-ER\n",
                    "Enable a Kaggle T4 and Internet. The notebook embeds source files "
                    "from the checkout, fetches pinned public inputs and makes no Hub "
                    "publication. Keep any optional HF access token in Kaggle Secrets.",
                ],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": code.splitlines(keepends=True),
            },
        ],
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}
        },
        "nbformat": 4,
        "nbformat_minor": 4,
    }
    args.folder.mkdir(parents=True, exist_ok=True)
    (args.folder / "veilix-er.ipynb").write_text(json.dumps(notebook, indent=2) + "\n")
    (args.folder / "kernel-metadata.json").write_text(
        json.dumps(
            {
                "id": args.kernel,
                "title": "VEILIX-ER",
                "code_file": "veilix-er.ipynb",
                "language": "python",
                "kernel_type": "notebook",
                "is_private": True,
                "enable_gpu": True,
                "enable_internet": True,
                "dataset_sources": [],
                "kernel_sources": [],
                "competition_sources": [],
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
