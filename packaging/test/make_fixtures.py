"""Synthetic files for the packaged-app end-to-end test (Phase 4 Step 6).

Creates <root>/files (organizer, duplicates, empty items) and <root>/conv (converter
input). Every file is synthetic and dated two days back, so the organizer's recent-file
safety buffer does not skip it. Refuses to write into a folder that already exists.
"""
import os
import sys
import time
from pathlib import Path


def main() -> int:
    root = Path(sys.argv[1]).resolve()
    files, conv = root / "files", root / "conv"
    for folder in (files, conv):
        if folder.exists():
            raise SystemExit(f"Refusing to reuse an existing folder: {folder}")
    (files / "nested").mkdir(parents=True)
    (files / "empty_folder").mkdir()
    conv.mkdir(parents=True)

    (files / "notes.txt").write_text("synthetic notes\n", encoding="utf-8")
    (files / "report.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (files / "script.md").write_text("# synthetic\n", encoding="utf-8")
    dup = b"synthetic duplicate content " * 64
    (files / "photo_copy.bin").write_bytes(dup)
    (files / "nested" / "photo_copy_2.bin").write_bytes(dup)
    (files / "zero.txt").write_bytes(b"")

    from PIL import Image

    Image.new("RGB", (64, 48), (40, 120, 200)).save(files / "picture.png")
    Image.new("RGB", (80, 60), (200, 80, 40)).save(conv / "sample.png")
    (conv / "sample.txt").write_text("Synthetic converter input.\n", encoding="utf-8")

    old = time.time() - 2 * 24 * 3600
    for path in list(files.rglob("*")) + list(conv.rglob("*")):
        os.utime(path, (old, old))
    print("fixtures ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
