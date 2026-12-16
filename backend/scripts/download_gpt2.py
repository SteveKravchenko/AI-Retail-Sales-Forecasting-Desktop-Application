"""Download the GPT-2 weights used for preprocessing into a local folder.

The installer ships these files so the forecasting service works offline:

    python scripts/download_gpt2.py --output ../build/models/gpt2

The service is then pointed at the folder with ``RSF_GPT2_MODEL`` (the
installer writes it to ``backend/.env``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

FILES = [
    "config.json",
    "generation_config.json",
    "merges.txt",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default="openai-community/gpt2", help="Hugging Face model id")
    parser.add_argument("--output", type=Path, required=True, help="Destination folder")
    parser.add_argument("--revision", default="main", help="Model revision (branch, tag or commit)")
    args = parser.parse_args(argv)

    from huggingface_hub import hf_hub_download

    args.output.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        path = hf_hub_download(args.repo, name, revision=args.revision, local_dir=args.output)
        print(f"{name}: {Path(path).stat().st_size:,} bytes")

    # Load once to prove the folder is complete.
    from transformers import AutoModel, AutoTokenizer

    AutoTokenizer.from_pretrained(args.output, local_files_only=True)
    AutoModel.from_pretrained(args.output, local_files_only=True)
    print(f"GPT-2 ready in {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
