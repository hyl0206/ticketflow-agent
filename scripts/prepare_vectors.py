"""One-time CC0 fastText extraction. No model code from the downloaded wheel is run."""

import argparse
import hashlib
import io
import json
import re
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

SOURCE = (
    "https://github.com/explosion/spacy-models/releases/download/"
    "zh_core_web_md-3.8.0/zh_core_web_md-3.8.0-py3-none-any.whl"
)
SHA = "bcf300540fbd15b1b0aac358f327f2a31de8992b346162d5600f843514da0e98"
PREFIX = "zh_core_web_md/zh_core_web_md-3.8.0/"


def extract(wheel: bytes, out: Path):
    import srsly
    from spacy.strings import hash_string

    if hashlib.sha256(wheel).hexdigest() != SHA:
        raise ValueError("Wheel checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:

        def vocab(name):
            return archive.read(PREFIX + "vocab/" + name)

        matrix = np.load(io.BytesIO(vocab("vectors")), allow_pickle=False)
        rows = srsly.msgpack_loads(vocab("key2row"))
        strings = json.loads(vocab("strings.json"))
        license_text = (
            archive.read(PREFIX + "LICENSES_SOURCES").decode().split("# Explosion fastText")[1]
        )
    if matrix.shape != (20000, 300) or "CC0" not in license_text:
        raise ValueError("Unexpected vector source")
    mapping = {
        w: rows[hash_string(w)]
        for w in strings
        if re.fullmatch(r"[\u4e00-\u9fff]{1,6}|[a-zA-Z0-9]{2,16}", w) and hash_string(w) in rows
    }
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("wb") as f:
        np.savez_compressed(
            f,
            weights=matrix.astype(np.float16),
            rows=np.frombuffer(
                json.dumps(
                    mapping, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                ).encode(),
                dtype=np.uint8,
            ),
            source=np.array(SHA),
        )
    print(
        f"Prepared {len(mapping)} tokens, {matrix.shape}, SHA256 {hashlib.sha256(out.read_bytes()).hexdigest()}"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", type=Path, help="local zh_core_web_md 3.8.0 wheel")
    parser.add_argument("--out", type=Path, default=Path("var/fasttext-zh.npz"))
    args = parser.parse_args()
    if args.wheel:
        wheel = args.wheel.read_bytes()
    else:
        with urllib.request.urlopen(SOURCE, timeout=120) as response:
            wheel = response.read(120_000_000)
    extract(wheel, args.out)


if __name__ == "__main__":
    main()
