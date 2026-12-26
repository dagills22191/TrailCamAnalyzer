"""Developer tool: build data/bird_text.npz from data/birds.json with BioCLIP 2.

Run after make_bird_lists.py, in an environment with open_clip_torch. Shipping the
text side means the app only ever runs the image side, and only for birds.
"""
import json
import sys
from pathlib import Path

import numpy as np
import open_clip
import torch
from huggingface_hub import snapshot_download

sys.path.insert(0, str(Path(__file__).parent.parent))
from tc_birds import BIOCLIP_FILES, BIOCLIP_REPO, BIOCLIP_REVISION  # noqa: E402

DATA = Path(__file__).parent.parent / "data"


def main():
    species = json.loads((DATA / "birds.json").read_text(encoding="utf-8"))["species"]
    folder = snapshot_download(BIOCLIP_REPO, revision=BIOCLIP_REVISION, allow_patterns=BIOCLIP_FILES)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model, _, _ = open_clip.create_model_and_transforms(f"local-dir:{folder}")
    tokenize = open_clip.get_tokenizer(f"local-dir:{folder}")
    model.eval().to(device)
    prompts = [f"a photo of {sci} with common name {common}." for sci, common in species]
    rows = []
    with torch.inference_mode():
        for k in range(0, len(prompts), 128):
            rows.append(model.encode_text(tokenize(prompts[k:k + 128]).to(device), normalize=True).float().cpu())
        scale = float(model.logit_scale.exp())
    text = torch.cat(rows).numpy().astype(np.float16)
    np.savez_compressed(DATA / "bird_text.npz", text=text, scale=scale, model=BIOCLIP_REVISION)
    print(text.shape, "scale", scale, (DATA / "bird_text.npz").stat().st_size, "bytes")


if __name__ == "__main__":
    main()
