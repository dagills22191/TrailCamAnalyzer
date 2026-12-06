"""GPU probing, SpeciesNet loading, and batched FP16 inference."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from trailcam.config import (
    Cancelled,
    INFERENCE_BATCH_SIZE,
    MODEL_HF_REPO,
    MODEL_HF_REVISION,
)
from trailcam.grouping import (
    sanitize_label,
    select_preview_candidate,
)

def detect_nvidia_gpu(timeout: float = 3.0) -> Optional[str]:
    """Return a short 'name, VRAM' description of the first NVIDIA GPU, or None.

    Uses nvidia-smi only, which queries the driver without initializing the CUDA
    runtime — so unlike torch.cuda it cannot hang on a broken setup and is safe
    to call on the UI thread.
    """
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    lines = [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()]
    return lines[0] if lines else None


def _self_invoke_cmd(extra: list[str]) -> list[str]:
    """Command that re-invokes this program with extra args, working both as a
    PyInstaller-frozen exe and as a plain `python trailcam_sorter.py` run."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *extra]
    entry = Path(__file__).resolve().parent.parent / "trailcam_sorter.py"
    return [sys.executable, str(entry), *extra]


def probe_cuda_usable(timeout: float = 180.0) -> bool:
    """Return True if torch can actually use a CUDA GPU.

    Runs the check in an isolated subprocess (via the hidden --cuda-probe entry
    point) so a hanging or crashing CUDA/driver init is killed by the timeout
    instead of freezing the caller — the failure mode that originally forced
    CPU-only. Safe to call from a background thread.

    The timeout is generous (180 s) because the very first launch of a freshly
    installed GPU build can be slow: Windows Defender scans the ~4 GB of bundled
    CUDA DLLs on first load, so `import torch` alone can take tens of seconds.
    A tight timeout here would wrongly fall back to CPU on first run.
    """
    try:
        r = subprocess.run(
            _self_invoke_cmd(["--cuda-probe"]),
            capture_output=True, timeout=timeout,
        )
        return r.returncode == 0
    except Exception:
        return False


def resolve_use_gpu(device: str, log: logging.Logger) -> bool:
    """Resolve a device preference ('auto' | 'gpu' | 'cpu') to a concrete yes/no.

    'cpu'/'gpu' are taken at face value (the GUI resolves 'auto' to a concrete
    choice up front via the safe subprocess probe). 'auto' here probes torch
    in-process, which is fine for the CLI — a hang is interruptible with Ctrl-C.
    """
    device = (device or "cpu").lower()
    if device == "cpu":
        return False
    if device == "gpu":
        return True
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _resolve_pinned_model(log: logging.Logger) -> Path:
    """Return the local folder holding the pinned SpeciesNet files.

    Uses the local cache when the pinned snapshot is complete (no network
    call); otherwise downloads it, resuming any partial download.
    """
    from huggingface_hub import snapshot_download

    try:
        local = Path(snapshot_download(
            MODEL_HF_REPO, revision=MODEL_HF_REVISION, local_files_only=True,
        ))
        info = json.loads((local / "info.json").read_text(encoding="utf-8"))
        if (local / info["classifier"]).is_file():
            log.info("Using cached SpeciesNet %s", info.get("version", "?"))
            return local
    except Exception:
        pass  # not cached, or incomplete — fall through to download

    log.info("Downloading SpeciesNet v4.0.2a via HuggingFace (no account needed)")
    return Path(snapshot_download(MODEL_HF_REPO, revision=MODEL_HF_REVISION))


def load_model(log: logging.Logger, use_gpu: bool = False):
    log.info("Loading SpeciesNet model (first run downloads ~1 GB of weights)...")
    t0 = time.time()

    # Intercept tqdm progress bars so kagglehub/huggingface download speed and
    # progress are visible in the Log tab instead of silently hanging.
    # kagglehub imports `from tqdm import tqdm` at module load time, so patching
    # tqdm.tqdm and tqdm.auto.tqdm is not enough — we must also patch the class
    # itself in-place (replace __init__ and update on the real class) so that
    # already-bound references pick up the hook too.
    _real_tqdm_init = None
    _real_tqdm_update = None
    try:
        import tqdm as _tqdm_mod

        _real_tqdm = _tqdm_mod.tqdm
        _real_tqdm_init = _real_tqdm.__init__
        _real_tqdm_update = _real_tqdm.update
        _last_logged: list[float] = [0.0]  # mutable cell for closure

        def _patched_init(self, *args, **kwargs):
            import sys as _sys
            # PyInstaller GUI apps have sys.stderr=None; redirect tqdm to a
            # no-op stream so it doesn't crash on write.
            if kwargs.get("file") is None and not getattr(_sys, "stderr", None):
                kwargs["file"] = open(os.devnull, "w")  # noqa: WPS515
                kwargs.setdefault("disable", True)
            _real_tqdm_init(self, *args, **kwargs)
            total = getattr(self, "total", None) or 0
            if total >= 1_048_576:  # only log files >= 1 MB
                log.info(
                    "Downloading model file: %.0f MB total",
                    total / 1_048_576,
                )

        def _patched_update(self, n=1):
            try:
                _real_tqdm_update(self, n)
            except Exception:
                pass
            import time as _time
            now = _time.monotonic()
            if now - _last_logged[0] >= 5.0 and (getattr(self, "total", None) or 0) >= 1_048_576:
                pct = 100.0 * self.n / self.total
                mb_done = self.n / 1_048_576
                mb_total = self.total / 1_048_576
                rate_mb = (self.format_dict.get("rate") or 0) / 1_048_576
                log.info(
                    "  Download: %.0f / %.0f MB (%.0f%%) — %.2f MB/s",
                    mb_done, mb_total, pct, rate_mb,
                )
                _last_logged[0] = now

        _real_tqdm.__init__ = _patched_init
        _real_tqdm.update = _patched_update
        _tqdm_mod.auto.tqdm = _real_tqdm
    except Exception:
        pass  # tqdm not available; silent fallback

    # Also intercept plain requests.get so the detector weights download
    # (which speciesnet fetches via raw requests, not tqdm) shows progress.
    # NOTE: this is a process-wide monkeypatch of requests.get, restored in the
    # finally block below. It is safe only because load_model runs on the single
    # sort worker thread and nothing else issues HTTP during model load. If a
    # second concurrent thread ever needs requests during this window, scope the
    # patch (e.g. thread-local) rather than patching the module global.
    _real_requests_get = None
    try:
        import requests as _requests

        _real_requests_get = _requests.get

        def _progress_get(url, **kwargs):
            resp = _real_requests_get(url, **kwargs)
            if not kwargs.get("stream"):
                return resp
            total = int(resp.headers.get("content-length", 0))
            if total > 10_485_760:  # only log for files >10 MB
                log.info("Downloading %s (%.0f MB)...", url.split("/")[-1], total / 1_048_576)
            orig_iter = resp.iter_content

            def _logged_iter_content(chunk_size=1):
                import time as _time
                downloaded = 0
                last_logged = 0.0
                for chunk in orig_iter(chunk_size=chunk_size):
                    downloaded += len(chunk)
                    now = _time.monotonic()
                    if total and now - last_logged >= 5.0:
                        log.info(
                            "  Download: %.0f / %.0f MB (%.0f%%)",
                            downloaded / 1_048_576,
                            total / 1_048_576,
                            100.0 * downloaded / total,
                        )
                        last_logged = now
                    yield chunk

            resp.iter_content = _logged_iter_content
            return resp

        _requests.get = _progress_get
    except Exception:
        pass

    try:
        import os as _os
        # Select the processing device by gating GPU visibility. This must be set
        # before speciesnet/torch are imported below, since torch reads it once at
        # import. CPU mode (the default) also sidesteps GPU-probe hangs seen on
        # some driver setups — the original reason this was forced CPU-only.
        _os.environ["CUDA_VISIBLE_DEVICES"] = "0" if use_gpu else "-1"
        # Suppress HuggingFace Windows symlink warning (cosmetic only).
        _os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

        # Always download from the HuggingFace mirror. speciesnet's built-in
        # DEFAULT_MODEL points at Kaggle, which now requires an API key/account
        # to download — that is what caused the original first-run hang. The
        # Addax HuggingFace mirror needs no account.
        #
        # We resolve the files ourselves at a pinned commit and hand speciesnet
        # the local folder. Letting speciesnet resolve "hf:<repo>" tracks the
        # repo's latest commit, so any upstream push (even a README edit)
        # re-downloads ~500 MB into a new snapshot folder and could silently
        # swap the model under users. Pinning keeps every install on the same
        # files and lets cached runs skip the network entirely.
        from speciesnet import SpeciesNet
        model_dir = _resolve_pinned_model(log)
        model = SpeciesNet(str(model_dir))

        # Report the device actually in use so a silent CPU fallback is visible.
        try:
            import torch as _torch
            if use_gpu and _torch.cuda.is_available():
                log.info("Inference device: GPU — %s", _torch.cuda.get_device_name(0))
            else:
                if use_gpu:
                    log.warning("GPU requested but CUDA is unavailable; running on CPU.")
                log.info("Inference device: CPU")
        except Exception:
            log.info("Inference device: CPU")
    finally:
        # Restore real tqdm methods and requests.get so nothing else is affected
        try:
            if _real_tqdm_init is not None:
                _real_tqdm.__init__ = _real_tqdm_init
                _real_tqdm.update = _real_tqdm_update
        except Exception:
            pass
        try:
            if _real_requests_get is not None:
                import requests as _requests
                _requests.get = _real_requests_get
        except Exception:
            pass

    log.info("Model ready in %.1f s", time.time() - t0)
    return model


def classify_images(
    model,
    image_paths: list[Path],
    country: Optional[str],
    region: Optional[str],
    log: logging.Logger,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    min_confidence: float = 0.0,
    preview_callback: Optional[Callable[[dict], None]] = None,
) -> dict[str, dict]:
    """Run SpeciesNet on representative images in cancellable batches.

    Processes image_paths in chunks of INFERENCE_BATCH_SIZE. Between chunks it
    honours cancel_event (raising Cancelled) and reports the fraction of images
    classified so far via progress_callback. Returns {filepath_str: prediction}.
    """
    total = len(image_paths)
    log.info("Running SpeciesNet on %d images...", total)
    t0 = time.time()

    lookup: dict[str, dict] = {}
    done = 0
    for start in range(0, total, INFERENCE_BATCH_SIZE):
        if cancel_event and cancel_event.is_set():
            raise Cancelled()
        chunk = image_paths[start:start + INFERENCE_BATCH_SIZE]
        instances = [{"filepath": str(p)} for p in chunk]
        kwargs: dict = {"instances_dict": {"instances": instances}}
        if country:
            kwargs["country"] = country
        if region:
            kwargs["admin1_region"] = region
        results = model.predict(**kwargs)
        batch_preds = results.get("predictions", [])
        for pred in batch_preds:
            lookup[pred["filepath"]] = pred
        if preview_callback is not None:
            candidate = select_preview_candidate(batch_preds, min_confidence)
            if candidate is not None:
                preview_callback(candidate)
        done += len(chunk)
        if progress_callback:
            progress_callback(done / total if total else 1.0)

    elapsed = time.time() - t0
    log.info("Inference done in %.1f s  (%.2f s/image)",
             elapsed, elapsed / max(total, 1))
    return lookup


def load_classifier_backend(backend: str, log: logging.Logger, use_gpu: bool = False):
    """Load the configured classifier backend."""
    if backend == "speciesnet":
        return load_model(log, use_gpu=use_gpu)
    raise ValueError(f"Unsupported classifier backend: {backend}")


def classify_with_backend(
    backend: str,
    model,
    image_paths: list[Path],
    country: Optional[str],
    region: Optional[str],
    log: logging.Logger,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    min_confidence: float = 0.0,
    preview_callback: Optional[Callable[[dict], None]] = None,
) -> dict[str, dict]:
    """Dispatch classification to the configured backend implementation."""
    if backend == "speciesnet":
        return classify_images(
            model, image_paths, country, region, log,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
            min_confidence=min_confidence,
            preview_callback=preview_callback,
        )
    raise ValueError(f"Unsupported classifier backend: {backend}")
