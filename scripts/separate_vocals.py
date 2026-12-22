#!/usr/bin/env python3
"""Separate vocals from short audio windows with the BS-RoFormer model (audio-separator).

Used by make_clips.py on this computer. Can also be run directly on a folder:

    python scripts/separate_vocals.py IN_DIR OUT_DIR

which writes OUT_DIR/<same relative path>.wav (vocals only) for every .wav under IN_DIR.
The Colab notebook (colab/separate_vocals.ipynb) does the same thing on a GPU.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

DEFAULT_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"


def _prefer_system_msvc_runtime() -> None:
    """Anaconda-based Pythons ship an old msvcp140.dll, and onnxruntime (which audio-separator
    imports) then fails with "DLL initialization routine failed" or crashes. Loading Windows' own
    copy first fixes it."""
    if os.name != "nt":
        return
    import ctypes
    dll = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "msvcp140.dll"
    if dll.exists():
        try:
            ctypes.WinDLL(str(dll))
        except OSError:
            pass


class Separation:
    def __init__(self, model_dir: Path, model: str = DEFAULT_MODEL, overlap: int = 2):
        """overlap: how many times each stretch of audio goes through the model. audio-separator's
        default is 8; 2 sounds nearly the same on short clips and is much faster on a CPU."""
        self.model_dir = Path(model_dir)
        self.model = model
        self.overlap = overlap
        self.tmp = None
        self.sep = None

    def __enter__(self):
        _prefer_system_msvc_runtime()
        from audio_separator.separator import Separator
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="vocals-"))
        if not (self.model_dir / self.model).exists():
            print(f"Downloading the model to {self.model_dir} (one time, ~640 MB)...", flush=True)
        self.sep = Separator(output_dir=str(self.tmp), output_format="WAV", output_single_stem="Vocals",
                             model_file_dir=str(self.model_dir), log_level=logging.WARNING,
                             mdxc_params={"segment_size": 256, "override_model_segment_size": False,
                                          "batch_size": 1, "overlap": self.overlap, "pitch_shift": 0})
        self.sep.load_model(model_filename=self.model)
        return self

    def run(self, src: Path, dest: Path) -> Path:
        outputs = self.sep.separate(str(src))
        if not outputs:
            raise RuntimeError(f"no output for {src}")
        produced = Path(outputs[0])
        if not produced.is_absolute():
            produced = self.tmp / produced.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(produced), str(dest))
        return dest

    def __exit__(self, *exc):
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    tools = Path(os.environ.get("VOCLE_TOOLS") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "vocle")
    files = sorted(src_dir.rglob("*.wav"))
    with Separation(tools / "models") as sep:
        for f in files:
            dest = out_dir / f.relative_to(src_dir)
            sep.run(f, dest)
            print("done", dest, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
