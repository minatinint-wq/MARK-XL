"""Explicit one-time public model setup. Runtime never downloads camera models."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import urllib.request

REVISION = "59596d7880f6504768df41d6daa586f5cb2b932f"
ASSETS = [
    ("yolov4-tiny.weights", "https://github.com/AlexeyAB/darknet/releases/download/yolov4/yolov4-tiny.weights", "cf9fbfd0f6d4869b35762f56100f50ed05268084078805f0e7989efe5bb8ca87"),
    ("yolov4-tiny.cfg", f"https://raw.githubusercontent.com/AlexeyAB/darknet/{REVISION}/cfg/yolov4-tiny.cfg", "f858e3724962eedf3ac44e3b6cb3f0c3d9ed067c306bb831f539c578b924c90e"),
    ("coco.names", f"https://raw.githubusercontent.com/AlexeyAB/darknet/{REVISION}/data/coco.names", "634a1132eb33f8091d60f2c346ababe8b905ae08387037aed883953b7329af84"),
    ("darknet-LICENSE", f"https://raw.githubusercontent.com/AlexeyAB/darknet/{REVISION}/LICENSE", "2021f0b8d6426fbf9a2f0126f1e8a7d3b1d7027c871b9979fa2543b9557000c4"),
]


def prepare(directory: Path | None = None) -> list[dict]:
    directory = directory or Path(__file__).resolve().parents[2] / "CACHE" / "vida-real-assets"
    directory.mkdir(parents=True, exist_ok=True)
    records = []
    for name, url, expected in ASSETS:
        file = directory / name
        raw = file.read_bytes() if file.is_file() else None
        if raw is None or hashlib.sha256(raw).hexdigest() != expected:
            with urllib.request.urlopen(url, timeout=60) as response:
                raw = response.read(30_000_001)
            if len(raw) > 30_000_000 or hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError("O asset público não passou na verificação: " + name)
            temporary = file.with_suffix(file.suffix + ".download")
            temporary.write_bytes(raw); temporary.replace(file)
        records.append({"file": name, "bytes": len(raw), "sha256": expected, "url": url})
    (directory / "provenance.json").write_text(json.dumps(records, indent=2), encoding="utf-8")
    return records


if __name__ == "__main__":
    print(json.dumps({"assets": prepare(), "private_data_uploaded": False}, ensure_ascii=False))
