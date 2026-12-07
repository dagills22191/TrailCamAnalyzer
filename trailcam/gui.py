"""CustomTkinter desktop GUI for TrailCam Sorter."""

from __future__ import annotations

import logging
import queue
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from trailcam.config import (
    COUNTRY_CODES,
    Cancelled,
    ERROR_RED,
    IMAGE_EXTS,
    LOG_FMT_SHORT,
    PREVIEW_MAX_SIDE,
    THEME,
    US_STATES,
    WARN_AMBER,
    __version__,
    _resolve_mode_color,
    display_path,
    fit_preview_size,
    format_run_summary,
    load_config,
    open_in_file_manager,
    resolve_startup_settings,
    save_config,
)
from trailcam.grouping import (
    check_dest_not_a_file,
    check_dest_not_in_source,
    read_exif_datetime,
    sanitize_label,
)
from trailcam.inference import (
    detect_nvidia_gpu,
    probe_cuda_usable,
)
from trailcam.pipeline import (
    run_sort,
)

class _QueueHandler(logging.Handler):
    """Logging handler that pushes formatted records into a queue."""
    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q

    def emit(self, record):
        self.q.put(("log", self.format(record)))


class _Tooltip:
    """Lightweight hover tooltip for a Tk/CTk widget — no external dependency.

    Shows a borderless popup after a short delay when the cursor enters the
    widget; hides it on leave or click. Colours mirror the _build_ui palette
    (INNER / TEXT / SEP).
    """

    def __init__(self, widget, text: str, *, delay: int = 400, wraplength: int = 260,
                 bg=THEME["input"], fg=THEME["text"], border=THEME["border"]):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.wraplength = wraplength
        self.bg = bg
        self.fg = fg
        self.border = border
        self._after_id = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        if self._tip is not None or not self.text:
            return
        import tkinter as tk
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self._tip = tk.Toplevel(self.widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{x}+{y}")
        tk.Label(
            self._tip, text=self.text, justify="left",
            bg=_resolve_mode_color(self.bg), fg=_resolve_mode_color(self.fg),
            wraplength=self.wraplength,
            font=("Segoe UI", 9), bd=0, relief="flat",
            highlightbackground=_resolve_mode_color(self.border),
            highlightthickness=1,
            padx=8, pady=5,
        ).pack()

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class TrailCamGUI:
    def __init__(self):
        import customtkinter as ctk
        self.ctk = ctk

        self._theme_mode = resolve_startup_settings(load_config())["theme"]
        ctk.set_appearance_mode(self._theme_mode)
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.title(f"TrailCam Sorter v{__version__}")
        self.root.geometry("820x720")
        self.root.resizable(True, True)
        self.root.minsize(680, 500)
        self.root.configure(fg_color=THEME["bg"])

        self._q: queue.Queue = queue.Queue()
        self._running = False
        self._busy = False
        self._anim_tick = 0.0
        self._cancel_event = threading.Event()
        # Live-preview state (reset each run in _on_run).
        self._auto_switching = False
        self._preview_shown = False
        self._user_switched_tabs = False
        self._preview_ctkimage = None
        self._preview_resize_job = None
        # Last usable preview area (logical px); a fallback for when the
        # Preview tab isn't laid out yet (e.g. first image arrives off-tab).
        self._preview_box = (560, 320)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_ui()
        # After the window is up, offer GPU on first run if hardware is present.
        self.root.after(400, self._maybe_prompt_gpu)

    def _build_ui(self):
        ctk = self.ctk
        self._settings = resolve_startup_settings(load_config())

        BG       = THEME["bg"]
        CARD     = THEME["surface"]
        INNER    = THEME["input"]
        HDR      = THEME["header"]
        GREEN    = THEME["accent"]
        GREEN_H  = THEME["accent_hi"]
        CANCEL   = THEME["cancel"]
        CANCEL_H = THEME["cancel_hi"]
        CLOSE_H  = THEME["close_hi"]
        TEXT     = THEME["text"]
        DIM      = THEME["dim"]
        MUTED    = THEME["muted"]
        SEP      = THEME["border"]
        # Defaults reused outside _build_ui (e.g. resetting after a pending cancel).
        self._progress_color = GREEN
        self._status_color = DIM
        self._err_color = ERROR_RED
        self._pending_result = None
        self._pending_error = None

        def section_header(text: str, parent=None):
            # Explicit themed bg (not "transparent"): transparent children of a
            # CTkScrollableFrame don't re-resolve their inherited color on a live
            # set_appearance_mode, so they'd stay dark after a toggle. BG matches
            # the scrollable/tab background, so the row blends in either mode.
            row = ctk.CTkFrame(parent if parent is not None else self.root, fg_color=BG)
            row.pack(fill="x", padx=16, pady=(10, 0))
            ctk.CTkLabel(
                row, text=text,
                font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
                text_color=MUTED,
            ).pack(side="left")
            ctk.CTkFrame(row, height=1, fg_color=SEP).pack(
                side="left", fill="x", expand=True, padx=(8, 0)
            )
            return row

        # ── Header ───────────────────────────────────────────────────────
        hdr = ctk.CTkFrame(self.root, corner_radius=0, fg_color=HDR)
        hdr.pack(fill="x")
        hdr_inner = ctk.CTkFrame(hdr, fg_color="transparent")
        hdr_inner.pack(fill="x", padx=20, pady=(16, 14))
        ctk.CTkLabel(
            hdr_inner,
            text="TrailCam Sorter",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            text_color=THEME["header_title"],
        ).pack(side="left")
        ctk.CTkLabel(
            hdr_inner,
            text="  ·  AI-powered species identification via Google SpeciesNet",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=THEME["header_sub"],
        ).pack(side="left", pady=(3, 0))

        # Sun/moon theme toggle — top-right of the header strip (CTk cannot put
        # widgets in the OS title bar). Glyph reflects the current mode.
        self.theme_btn = ctk.CTkButton(
            hdr_inner, text=("🌙" if self._theme_mode == "dark" else "☀"),
            width=36, height=28,
            fg_color=INNER, hover_color=CLOSE_H, text_color=TEXT,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=15),
            command=self._on_toggle_theme,
        )
        self.theme_btn.pack(side="right")

        # ── Tabbed body + persistent run bar ─────────────────────────────
        # The run bar is packed first against the bottom so it stays pinned;
        # the tabview then fills the remaining space above it.
        run_bar = ctk.CTkFrame(self.root, fg_color=BG)
        run_bar.pack(side="bottom", fill="x")

        self.tabs = ctk.CTkTabview(
            self.root, fg_color=BG,
            segmented_button_fg_color=CARD,
            segmented_button_selected_color=THEME["tab_selected"],
            segmented_button_selected_hover_color=THEME["tab_sel_hover"],
            segmented_button_unselected_color=CARD,
            segmented_button_unselected_hover_color=CLOSE_H,
            text_color=TEXT,
            command=self._on_tab_changed,
        )
        self.tabs.pack(side="top", fill="both", expand=True, padx=8, pady=(6, 0))
        self.tabs.add("Setup")
        self.tabs.add("Log")
        self.tabs.add("Preview")
        # Equal-width tabs: fix the segmented button's total width and turn off
        # dynamic resizing so its three weight-1 columns split evenly instead of
        # sizing to each label's length.
        self.tabs._segmented_button.configure(
            dynamic_resizing=False, width=330, height=32
        )
        # Setup content scrolls so advanced mode can never overflow its tab.
        setup_tab = ctk.CTkScrollableFrame(self.tabs.tab("Setup"), fg_color="transparent")
        setup_tab.pack(fill="both", expand=True)
        runlog_tab = self.tabs.tab("Log")

        # ── Folders ──────────────────────────────────────────────────────
        section_header("INPUT / OUTPUT", setup_tab)
        folders = ctk.CTkFrame(setup_tab, fg_color=CARD, corner_radius=8)
        folders.pack(fill="x", padx=16, pady=(6, 0))
        folders.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            folders, text="Source",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=DIM, width=64, anchor="w",
        ).grid(row=0, column=0, padx=(16, 6), pady=(16, 6), sticky="w")
        self.src_var = ctk.StringVar(value=display_path(self._settings["last_source"]))
        ctk.CTkEntry(
            folders, textvariable=self.src_var,
            placeholder_text="Select the folder containing trail-cam files…",
            fg_color=INNER, border_color=SEP, border_width=1,
        ).grid(row=0, column=1, padx=4, pady=(16, 6), sticky="ew")
        ctk.CTkButton(
            folders, text="Browse", width=80,
            fg_color=INNER, hover_color=CLOSE_H,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=12), text_color=DIM,
            command=lambda: self._browse(self.src_var, "Select trail-cam folder"),
        ).grid(row=0, column=2, padx=(4, 16), pady=(16, 6))

        ctk.CTkLabel(
            folders, text="Output",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=DIM, width=64, anchor="w",
        ).grid(row=1, column=0, padx=(16, 6), pady=(6, 16), sticky="w")
        self.out_var = ctk.StringVar(value=display_path(self._settings["last_output"]))
        ctk.CTkEntry(
            folders, textvariable=self.out_var,
            fg_color=INNER, border_color=SEP, border_width=1,
        ).grid(row=1, column=1, padx=4, pady=(6, 16), sticky="ew")
        ctk.CTkButton(
            folders, text="Browse", width=80,
            fg_color=INNER, hover_color=CLOSE_H,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=12), text_color=DIM,
            command=lambda: self._browse(self.out_var, "Select output folder"),
        ).grid(row=1, column=2, padx=(4, 16), pady=(6, 16))

        # ── Options ──────────────────────────────────────────────────────
        section_header("OPTIONS", setup_tab)
        opts = ctk.CTkFrame(setup_tab, fg_color=CARD, corner_radius=8)
        opts.pack(fill="x", padx=16, pady=(6, 0))

        def tip(widget, text):
            # _Tooltip defaults to themed (light, dark) roles and resolves them
            # against the active mode each time it is shown.
            _Tooltip(widget, text)
            return widget

        basic_row = ctk.CTkFrame(opts, fg_color="transparent")
        basic_row.pack(fill="x", padx=16, pady=(12, 8))

        self.recursive_var = ctk.BooleanVar(value=self._settings["recursive"])
        tip(ctk.CTkCheckBox(
            basic_row, text="Scan subfolders", variable=self.recursive_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Also search inside subfolders of the source folder, not just the top level.").pack(side="left", padx=(0, 22))

        self.move_var = ctk.BooleanVar(value=self._settings["move"])
        tip(ctk.CTkCheckBox(
            basic_row, text="Move files", variable=self.move_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Move originals into the output folder instead of copying. Off = copies are made, originals left untouched.").pack(side="left", padx=(0, 22))

        self.dry_var = ctk.BooleanVar(value=self._settings["dry_run"])
        tip(ctk.CTkCheckBox(
            basic_row, text="Dry run", variable=self.dry_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Preview what would happen — no files are moved or copied.").pack(side="left", padx=(0, 22))

        # Output/event-handling toggles (previously behind 'Advanced mode').
        chk_row = ctk.CTkFrame(opts, fg_color="transparent")
        chk_row.pack(fill="x", padx=16, pady=(0, 8))

        self.subfolders_var = ctk.BooleanVar(value=self._settings["species_subfolders"])
        tip(ctk.CTkCheckBox(
            chk_row, text="Species subfolders", variable=self.subfolders_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Create one subfolder per species in the output folder. Off = all sorted files go in a single folder.").pack(side="left", padx=(0, 22))

        self.sharpness_var = ctk.BooleanVar(value=self._settings["sharpness"])
        tip(ctk.CTkCheckBox(
            chk_row, text="Pick sharpest frame", variable=self.sharpness_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "When an event has several frames, keep only the sharpest. Requires OpenCV.").pack(side="left", padx=(0, 22))

        self.exif_var = ctk.BooleanVar(value=self._settings["exif_fallback"])
        tip(ctk.CTkCheckBox(
            chk_row, text="EXIF/modified-time fallback", variable=self.exif_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "When a filename has no timestamp, use EXIF data or the file's modified time to group events. Recommended.").pack(side="left")

        chk_row2 = ctk.CTkFrame(opts, fg_color="transparent")
        chk_row2.pack(fill="x", padx=16, pady=(0, 8))

        self.dedupe_var = ctk.BooleanVar(value=self._settings["dedupe_exact"])
        tip(ctk.CTkCheckBox(
            chk_row2, text="Skip exact duplicates", variable=self.dedupe_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Skip files whose contents are byte-for-byte identical to one already sorted "
           "(compared by hash). With Move on, duplicate originals are left in the source folder.").pack(side="left", padx=(0, 22))

        self.csv_var = ctk.BooleanVar(value=self._settings["write_csv"])
        tip(ctk.CTkCheckBox(
            chk_row2, text="Write CSV report", variable=self.csv_var,
            fg_color=GREEN, hover_color=GREEN_H, checkmark_color="white",
        ), "Also write a spreadsheet-friendly _sort_report.csv of species counts to the output folder.").pack(side="left")

        device_row = ctk.CTkFrame(opts, fg_color="transparent")
        device_row.pack(fill="x", padx=16, pady=(0, 8))
        ctk.CTkLabel(
            device_row, text="Processing",
            font=ctk.CTkFont(size=11), text_color=DIM,
        ).pack(side="left", padx=(0, 6))
        # Map persisted device value -> display label (undecided shows CPU until
        # the first-run GPU prompt resolves it).
        self.device_var = ctk.StringVar(
            value=self._device_display(self._settings["device"] or "cpu")
        )
        self.device_combo = ctk.CTkComboBox(
            device_row, variable=self.device_var, width=90,
            values=["Auto", "GPU", "CPU"], state="readonly",
            fg_color=INNER, border_color=SEP, button_color=SEP,
            button_hover_color=CLOSE_H, dropdown_fg_color=INNER,
            dropdown_hover_color=CLOSE_H, dropdown_text_color=TEXT,
            command=lambda _v: save_config({"device": self._device_value()}),
        )
        self.device_combo.pack(side="left", padx=(0, 10))
        tip(self.device_combo,
            "Where identification runs. CPU = always (safe default). GPU = use a "
            "detected NVIDIA GPU (much faster). Auto = GPU if usable, else CPU. "
            "Changes take effect on the next app launch.")
        self.device_hint = ctk.CTkLabel(
            device_row, text="", font=ctk.CTkFont(size=10), text_color=MUTED,
        )
        self.device_hint.pack(side="left")

        basic_geo_row = ctk.CTkFrame(opts, fg_color="transparent")
        basic_geo_row.pack(fill="x", padx=16, pady=(0, 6))

        ctk.CTkLabel(
            basic_geo_row,
            text="Country",
            font=ctk.CTkFont(size=11),
            text_color=DIM,
        ).pack(side="left", padx=(0, 6))
        self.country_var = ctk.StringVar(value=self._settings["country"])
        self.country_combo = ctk.CTkComboBox(
            basic_geo_row,
            variable=self.country_var,
            width=96,
            values=COUNTRY_CODES,
            fg_color=INNER,
            border_color=SEP,
            button_color=SEP,
            button_hover_color=CLOSE_H,
            dropdown_fg_color=INNER,
            dropdown_hover_color=CLOSE_H,
            dropdown_text_color=TEXT,
            command=self._on_country_change,
        )
        self.country_combo.pack(side="left", padx=(0, 20))
        tip(self.country_combo,
            "Restrict species predictions to those plausible for this location. Region applies to the USA only.")

        ctk.CTkLabel(
            basic_geo_row,
            text="Region (US)",
            font=ctk.CTkFont(size=11),
            text_color=DIM,
        ).pack(side="left", padx=(0, 6))
        self.region_var = ctk.StringVar(value=self._settings["region"])
        self.region_combo = ctk.CTkComboBox(
            basic_geo_row,
            variable=self.region_var,
            width=86,
            values=US_STATES,
            state="disabled",
            fg_color=INNER,
            border_color=SEP,
            button_color=SEP,
            button_hover_color=CLOSE_H,
            dropdown_fg_color=INNER,
            dropdown_hover_color=CLOSE_H,
            dropdown_text_color=TEXT,
        )
        self.region_combo.pack(side="left", padx=(0, 28))
        tip(self.region_combo,
            "US state to refine geofencing. Only used when Country is USA.")

        ctk.CTkLabel(
            basic_geo_row,
            text="Confidence",
            font=ctk.CTkFont(size=11),
            text_color=DIM,
        ).pack(side="left", padx=(0, 8))
        self.conf_var = ctk.DoubleVar(value=self._settings["confidence"])
        conf_slider = ctk.CTkSlider(
            basic_geo_row,
            from_=0.1,
            to=0.9,
            number_of_steps=16,
            variable=self.conf_var,
            width=140,
            button_color=GREEN,
            button_hover_color=GREEN_H,
            progress_color=GREEN,
            fg_color=INNER,
            command=lambda v: self.conf_label.configure(text=f"{float(v):.2f}"),
        )
        conf_slider.pack(side="left")
        tip(conf_slider,
            "Minimum certainty to file a detection under a species. "
            "Lower = more results but more mistakes; higher = fewer, surer results.")
        self.conf_label = ctk.CTkLabel(
            basic_geo_row,
            text=f"{self._settings['confidence']:.2f}",
            width=40,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT,
        )
        self.conf_label.pack(side="left", padx=(6, 18))

        ctk.CTkLabel(
            opts,
            text="Geofencing optional · Region applies to USA only · lower confidence = more results",
            font=ctk.CTkFont(size=10),
            text_color=MUTED,
            anchor="w",
        ).pack(fill="x", anchor="w", padx=16, pady=(0, 6))

        # Sync region combo enabled-state to the restored country.
        self._on_country_change(self._settings["country"])

        # ── Run controls (persistent bar, visible from both tabs) ────────
        run_card = ctk.CTkFrame(run_bar, fg_color=CARD, corner_radius=8)
        run_card.pack(fill="x", padx=16, pady=(8, 10))

        btn_row = ctk.CTkFrame(run_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(14, 8))
        btn_row.columnconfigure(0, weight=1)

        self.run_btn = ctk.CTkButton(
            btn_row, text="▶  Run Sort", height=44,
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            fg_color=GREEN, hover_color=GREEN_H, text_color=THEME["on_accent"],
            text_color_disabled=THEME["on_accent"],
            command=self._on_run,
        )
        self.run_btn.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.cancel_btn = ctk.CTkButton(
            btn_row, text="Cancel", height=44, width=100,
            fg_color=CANCEL, hover_color=CANCEL_H,
            font=ctk.CTkFont(size=13), state="disabled",
            command=self._on_cancel,
        )
        self.cancel_btn.grid(row=0, column=1, padx=(0, 8))

        self.close_btn = ctk.CTkButton(
            btn_row, text="Close", height=44, width=86,
            fg_color=INNER, hover_color=CLOSE_H,
            border_width=1, border_color=SEP,
            font=ctk.CTkFont(size=13), text_color=DIM,
            command=self._on_close,
        )
        self.close_btn.grid(row=0, column=2)

        prog_row = ctk.CTkFrame(run_card, fg_color="transparent")
        prog_row.pack(fill="x", padx=14, pady=(0, 6))
        prog_row.columnconfigure(0, weight=1)

        self.progress = ctk.CTkProgressBar(
            prog_row, height=8,
            fg_color=INNER, progress_color=GREEN,
        )
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.progress.set(0)

        self.pct_label = ctk.CTkLabel(
            prog_row, text="", width=42,
            font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT,
        )
        self.pct_label.grid(row=0, column=1)

        self.status_label = ctk.CTkLabel(
            run_card, text="",
            font=ctk.CTkFont(size=11), text_color=DIM, anchor="w",
        )
        self.status_label.pack(anchor="w", padx=14, pady=(2, 12))

        # ── Summary card (populated on completion) ───────────────────────
        self.summary_card = ctk.CTkFrame(runlog_tab, fg_color=INNER, corner_radius=8)
        # Not packed yet; _render_summary packs it when there is something to show.

        self.summary_banner = ctk.CTkLabel(
            self.summary_card, text="", anchor="w",
            font=ctk.CTkFont(size=12, weight="bold"),
        )  # packed/hidden dynamically

        self._summary_header_row = header_row = ctk.CTkFrame(self.summary_card, fg_color="transparent")
        header_row.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            header_row, text="RESULTS", anchor="w",
            font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT,
        ).pack(side="left")
        self.open_folder_btn = ctk.CTkButton(
            header_row, text="Open folder", height=28, width=110,
            fg_color=GREEN, hover_color=GREEN_H, text_color=THEME["on_accent"],
            text_color_disabled=THEME["on_accent"],
            font=ctk.CTkFont(size=12), command=self._open_folder,
        )
        self.open_folder_btn.pack(side="right")

        self.summary_body = ctk.CTkLabel(
            self.summary_card, text="", anchor="w", justify="left",
            font=ctk.CTkFont(size=12, family="Consolas"), text_color=TEXT,
        )
        self.summary_body.pack(fill="x", padx=12, pady=(0, 4))

        self.summary_meta = ctk.CTkLabel(
            self.summary_card, text="", anchor="w", justify="left",
            font=ctk.CTkFont(size=11), text_color=DIM,
        )
        self.summary_meta.pack(fill="x", padx=12, pady=(0, 10))

        # ── Activity log ─────────────────────────────────────────────────
        self._log_header_row = section_header("ACTIVITY LOG", runlog_tab)
        self.log_box = ctk.CTkTextbox(
            runlog_tab,
            height=140,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color=CARD,
            text_color=THEME["log_text"],
            border_color=SEP, border_width=1,
            scrollbar_button_color=SEP,
            scrollbar_button_hover_color=GREEN,
        )
        self.log_box.pack(fill="both", expand=True, padx=16, pady=(6, 16))

        # ── Preview tab (live representative ID during a run) ─────────────
        from PIL import Image as _PILImage
        preview_tab = self.tabs.tab("Preview")
        # 1x1 transparent placeholder: configure(image=None) is a no-op in
        # CTkLabel, so to reliably clear a prior run's photo on reset we swap in
        # this invisible image (public API, no private-widget access).
        self._blank_preview_img = ctk.CTkImage(
            light_image=_PILImage.new("RGBA", (1, 1), (0, 0, 0, 0)),
            dark_image=_PILImage.new("RGBA", (1, 1), (0, 0, 0, 0)), size=(1, 1),
        )
        self.preview_image_label = ctk.CTkLabel(
            preview_tab, text="Waiting for the first confident ID…",
            text_color=DIM, font=ctk.CTkFont(family="Segoe UI", size=13),
        )
        self.preview_image_label.pack(pady=(28, 12))
        self.preview_species_label = ctk.CTkLabel(
            preview_tab, text="",
            text_color=TEXT, font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
        )
        self.preview_species_label.pack()
        self.preview_meta_label = ctk.CTkLabel(
            preview_tab, text="",
            text_color=DIM, font=ctk.CTkFont(family="Segoe UI", size=11),
        )
        self.preview_meta_label.pack(pady=(2, 0))
        # Refit the preview whenever the tab changes size (resize/maximize,
        # or the tab being shown for the first time).
        preview_tab.bind("<Configure>", self._on_preview_tab_resized, add="+")

    def _on_toggle_theme(self):
        """Flip light/dark live and persist the choice. Safe mid-run — it is a
        pure re-color (CTk re-resolves tuple colors), no rebuild or thread work."""
        self._theme_mode = "light" if self._theme_mode == "dark" else "dark"
        self.ctk.set_appearance_mode(self._theme_mode)
        self.theme_btn.configure(text=("🌙" if self._theme_mode == "dark" else "☀"))
        save_config({"theme": self._theme_mode})

    def _on_country_change(self, value: str):
        if value == "USA":
            self.region_combo.configure(state="normal")
        else:
            self.region_var.set("")
            self.region_combo.configure(state="disabled")

    @staticmethod
    def _device_display(value: str) -> str:
        return {"auto": "Auto", "gpu": "GPU", "cpu": "CPU"}.get((value or "cpu").lower(), "CPU")

    def _device_value(self) -> str:
        return {"Auto": "auto", "GPU": "gpu", "CPU": "cpu"}.get(self.device_var.get(), "cpu")

    def _set_device(self, value: str):
        """Persist a resolved device choice and reflect it in the dropdown."""
        self._settings["device"] = value
        self.device_var.set(self._device_display(value))
        save_config({"device": value})

    def _maybe_prompt_gpu(self):
        """First-run only (no saved device preference): detect an NVIDIA GPU off
        the UI thread and, if found, offer to use it."""
        if self._settings.get("device"):
            return

        def detect():
            name = detect_nvidia_gpu()
            self.root.after(0, lambda: self._on_gpu_detected(name))

        threading.Thread(target=detect, daemon=True).start()

    def _on_gpu_detected(self, name: Optional[str]):
        if not name:
            # No usable GPU — settle on CPU so we never ask again.
            self._set_device("cpu")
            return
        self.device_hint.configure(text=f"detected: {name}")
        from tkinter import messagebox
        use = messagebox.askyesno(
            "Use your GPU?",
            f"An NVIDIA GPU was detected:\n\n    {name}\n\n"
            "Use it to speed up species identification?\n\n"
            "If the GPU can't be initialized it falls back to CPU automatically. "
            "You can change this any time under Processing.",
            parent=self.root,
        )
        if not use:
            self._set_device("cpu")
            return
        # Verify torch can really use it before committing (safe subprocess probe).
        self.status_label.configure(
            text="Checking GPU… (one-time; may take a minute or two on first launch)")

        def verify():
            ok = probe_cuda_usable()
            self.root.after(0, lambda: self._finish_gpu_choice(ok, name))

        threading.Thread(target=verify, daemon=True).start()

    def _finish_gpu_choice(self, ok: bool, name: str):
        self.status_label.configure(text="")
        if ok:
            self._set_device("gpu")
            self._append_log(f"GPU enabled for this and future runs: {name}")
        else:
            self._set_device("cpu")
            from tkinter import messagebox
            messagebox.showinfo(
                "Using CPU",
                "The GPU could not be initialized, so processing will use the CPU. "
                "You can try again later from the Processing dropdown.",
                parent=self.root,
            )

    def _browse(self, var, title: str):
        from tkinter import filedialog
        folder = filedialog.askdirectory(title=title, parent=self.root)
        if folder:
            var.set(display_path(folder))

    def _set_progress(self, value: float):
        self._busy = False
        self.progress.set(value)
        self.pct_label.configure(text=f"{int(value * 100)}%")

    def _append_log(self, msg: str):
        self.log_box.insert("end", msg + "\n")
        self.log_box.see("end")

    def _poll(self):
        import math
        try:
            while True:
                kind, value = self._q.get_nowait()
                if kind == "log":
                    self._append_log(value)
                elif kind == "progress":
                    self._set_progress(value)
                elif kind == "status":
                    self.status_label.configure(text=value)
                    # Switch to animated bar during model load and inference
                    busy = any(k in value for k in ("Loading model", "Running inference"))
                    self._busy = busy
                    if busy:
                        self.pct_label.configure(text="")
                elif kind == "result":
                    self._pending_result = value
                elif kind == "preview":
                    self._render_preview(value)
                elif kind == "error":
                    self._pending_error = value
                elif kind == "done":
                    self._set_progress(1.0 if value == "ok" else self.progress.get())
                    self.run_btn.configure(state="normal", text="▶  Run Sort")
                    # Clear the transient "cancelling" affordances now that the
                    # run has actually stopped — otherwise the amber status/bar
                    # and "Cancelling…" button linger until the next run.
                    self.cancel_btn.configure(state="disabled", text="Cancel")
                    self.progress.configure(progress_color=self._progress_color)
                    if value == "cancelled":
                        self.status_label.configure(
                            text="Cancelled.", text_color=self._status_color
                        )
                    self.close_btn.configure(state="normal")
                    self._running = False
                    self._render_summary(value)
                    return
        except queue.Empty:
            pass
        # Animate progress bar during busy (indeterminate) phases
        if self._busy:
            self._anim_tick += 0.12
            self.progress.set(0.5 + 0.42 * math.sin(self._anim_tick))
        if self._running:
            self.root.after(100, self._poll)

    def _on_cancel(self):
        self._cancel_event.set()
        self.cancel_btn.configure(state="disabled", text="Cancelling…")
        if self._busy:
            # Model load / inference run as a single atomic call and cannot be
            # interrupted partway; cancel takes effect the moment it returns.
            # Recolour the bar + status amber so the pending cancel is obvious
            # even though the bar keeps animating (work IS still happening).
            self.progress.configure(progress_color=WARN_AMBER)
            self.status_label.configure(
                text="⚠ Cancelling — finishing current inference batch first…",
                text_color=WARN_AMBER,
            )
            self._append_log(
                "Cancelling — the current inference batch can't be stopped midway; "
                "it will stop as soon as that finishes (the bar keeps moving until then)."
            )
        else:
            self._append_log("Cancelling — will stop after the current operation…")

    def _render_summary(self, status: str):
        """Populate + show the summary card from stashed result/error state.

        Called once from the 'done' handler. `status` is 'ok' | 'cancelled' |
        'error'. Cancelled runs show nothing (card stays hidden).
        """
        if status == "error":
            msg = self._pending_error or "Run failed — see the activity log for details."
            self.summary_banner.configure(text=f"⚠ Error: {msg}", text_color=self._err_color)
            self.summary_banner.pack(fill="x", padx=12, pady=(10, 0), before=self._summary_header_row)
            self.summary_body.configure(text="")
            self.summary_meta.configure(text="")
            self.open_folder_btn.configure(state="disabled")
            self.summary_card.pack(fill="x", padx=16, pady=(6, 10), before=self._log_header_row)
            from tkinter import messagebox
            messagebox.showerror("Sort failed", msg, parent=self.root)
            return

        if status != "ok" or self._pending_result is None:
            return  # cancelled or nothing to show

        s = format_run_summary(self._pending_result)
        self._summary_output = s["output"]

        if s["banner"] is not None:
            _, text = s["banner"]  # dry-run banner
            self.summary_banner.configure(text=text, text_color=WARN_AMBER)
            self.summary_banner.pack(fill="x", padx=12, pady=(10, 0), before=self._summary_header_row)
        else:
            self.summary_banner.pack_forget()

        width = 30
        lines = [f"{label:.<{width}} {count}" for label, count in s["rows"]]
        lines.append(f"{'-' * width}")
        lines.append(f"{'TOTAL':.<{width}} {s['total']}")
        self.summary_body.configure(text="\n".join(lines))

        meta_parts = [s["timing"]]
        if s["reports"]:
            meta_parts.append("report: " + " · ".join(s["reports"]))
        self.summary_meta.configure(text="\n".join(meta_parts))

        # A dry run writes nothing, so there is no output to open.
        self.open_folder_btn.configure(state="disabled" if s["banner"] is not None else "normal")
        self.summary_card.pack(fill="x", padx=16, pady=(6, 10), before=self._log_header_row)

    def _on_tab_changed(self):
        """User clicked a tab — record it so we stop auto-switching for the rest
        of the run. Defensive guard: in current CustomTkinter a programmatic
        tabs.set() does NOT fire this command (only real clicks do), but the
        _auto_switching guard keeps us correct even if that ever changes."""
        if not self._auto_switching:
            self._user_switched_tabs = True

    def _on_preview_candidate(self, candidate: dict):
        """Worker-thread callback: decode + caption a representative image and
        hand it to the UI thread via the queue. Never raises into the run."""
        try:
            from PIL import Image
            path = Path(candidate["filepath"])
            with Image.open(path) as im:
                im = im.convert("RGB")
                # Keep enough detail for a maximized window; the UI scales it
                # to fit the Preview tab (see _fit_preview).
                im.thumbnail((PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE))
            ts = read_exif_datetime(path)
            if ts is None:
                try:
                    ts = datetime.fromtimestamp(path.stat().st_mtime)
                except Exception:
                    ts = None
            when = ts.strftime("%Y-%m-%d %H:%M:%S") if ts else "—"
            label = candidate.get("prediction", "") or ""
            self._q.put(("preview", {
                "image": im,
                "size": (im.width, im.height),
                "species": sanitize_label(label) if label else "Unknown",
                "score": float(candidate.get("prediction_score", 0.0) or 0.0),
                "filename": path.name,
                "when": when,
            }))
        except Exception:
            logging.getLogger("trailcam_gui").debug(
                "Preview decode failed for %s", candidate.get("filepath"),
                exc_info=True,
            )

    def _render_preview(self, payload: dict):
        """UI-thread: show the decoded preview image + caption, and auto-switch
        to the Preview tab on the first one only."""
        img = payload["image"]
        self._preview_ctkimage = self.ctk.CTkImage(
            light_image=img, dark_image=img, size=payload["size"]
        )
        self._fit_preview()
        self.preview_image_label.configure(image=self._preview_ctkimage, text="")
        self.preview_species_label.configure(
            text=f"{payload['species']}   {payload['score'] * 100:.0f}%"
        )
        self.preview_meta_label.configure(
            text=f"{payload['filename']} · {payload['when']}"
        )
        if not self._preview_shown and not self._user_switched_tabs:
            self._auto_switching = True
            self.tabs.set("Preview")
            self._auto_switching = False
        self._preview_shown = True

    def _on_preview_tab_resized(self, _event=None):
        """Debounce window resizes: refit once dragging pauses (~80 ms)."""
        if self._preview_resize_job is not None:
            self.root.after_cancel(self._preview_resize_job)
        self._preview_resize_job = self.root.after(80, self._fit_preview)

    def _fit_preview(self):
        """Scale the current preview image to fill the Preview tab above the
        caption, keeping aspect ratio and never enlarging past the source."""
        self._preview_resize_job = None
        img = self._preview_ctkimage
        if img is None:
            return
        # winfo sizes are physical pixels, but CTkImage sizes and pack paddings
        # are logical (CTk multiplies both by display scaling), so work in
        # logical pixels throughout.
        scale = self.ctk.ScalingTracker.get_widget_scaling(self.preview_image_label) or 1.0
        tab = self.tabs.tab("Preview")
        tab_w, tab_h = tab.winfo_width(), tab.winfo_height()
        if tab_w > 1 and tab_h > 1:  # 1x1 means the tab isn't laid out/visible
            captions = (self.preview_species_label.winfo_reqheight()
                        + self.preview_meta_label.winfo_reqheight()) / scale
            # Minus pack paddings (28+12 around the image, 2 above meta) and a
            # small bottom/side margin.
            self._preview_box = (tab_w / scale - 32,
                                 tab_h / scale - captions - 28 - 12 - 2 - 16)
        box_w, box_h = (max(1, int(v)) for v in self._preview_box)
        src = img.cget("light_image")
        img.configure(size=fit_preview_size(src.width, src.height, box_w, box_h))

    def _open_folder(self):
        path = getattr(self, "_summary_output", None)
        if not path:
            return
        try:
            open_in_file_manager(Path(path))
        except ValueError as e:
            self._append_log(str(e))

    def _collect_settings(self) -> dict:
        """Read current GUI fields into a config dict for persistence.

        Excludes the move/dry_run action toggles, which always start in the
        safe state on the next launch.
        """
        return {
            "last_source": self.src_var.get().strip(),
            "last_output": self.out_var.get().strip(),
            "recursive": self.recursive_var.get(),
            "country": self.country_var.get().strip(),
            "region": self.region_var.get().strip(),
            "confidence": self.conf_var.get(),
            "species_subfolders": self.subfolders_var.get(),
            "sharpness": self.sharpness_var.get(),
            "exif_fallback": self.exif_var.get(),
            "dedupe_exact": self.dedupe_var.get(),
            "write_csv": self.csv_var.get(),
            "device": self._device_value(),
        }

    def _on_close(self):
        """Window-close handler: confirm and cancel a running sort before quitting."""
        if self._running:
            from tkinter import messagebox
            if not messagebox.askyesno(
                "Quit while running?",
                "A sort is still running. Cancel it and quit?",
                parent=self.root,
            ):
                return
            self._cancel_event.set()
        save_config(self._collect_settings())
        self.root.destroy()

    def _on_run(self):
        if self._running:
            return

        src_str = self.src_var.get().strip()
        if not src_str:
            self._append_log("Please select a source folder first.")
            return
        source = Path(src_str)
        if not source.is_dir():
            self._append_log(f"Folder not found: {source}")
            return

        dest_root = Path(self.out_var.get().strip()).resolve()
        try:
            check_dest_not_a_file(dest_root)
            check_dest_not_in_source(source.resolve(), dest_root)
        except ValueError as e:
            from tkinter import messagebox
            messagebox.showerror("Invalid output folder", str(e), parent=self.root)
            self._append_log(str(e))
            return

        save_config(self._collect_settings())

        self.log_box.delete("1.0", "end")
        self._set_progress(0)
        self.progress.configure(progress_color=self._progress_color)
        self.pct_label.configure(text="")
        self.status_label.configure(text="", text_color=self._status_color)
        self.summary_card.pack_forget()
        self._pending_result = None
        self._pending_error = None
        self._summary_output = None
        self._cancel_event.clear()
        self.run_btn.configure(state="disabled", text="Running…")
        self.cancel_btn.configure(state="normal", text="Cancel")
        self.close_btn.configure(state="disabled")
        # Reset live-preview state for this run.
        self._preview_shown = False
        self._user_switched_tabs = False
        self._preview_ctkimage = None
        self.preview_image_label.configure(
            image=self._blank_preview_img, text="Waiting for the first confident ID…"
        )
        self.preview_species_label.configure(text="")
        self.preview_meta_label.configure(text="")
        self.tabs.set("Log")  # streaming log covers model load + first batch
        self._running = True
        self.root.after(100, self._poll)

        log = logging.getLogger("trailcam_gui")
        log.setLevel(logging.DEBUG)
        log.handlers.clear()
        handler = _QueueHandler(self._q)
        handler.setFormatter(logging.Formatter(LOG_FMT_SHORT))
        log.addHandler(handler)

        country = self.country_var.get().strip() or None
        region = self.region_var.get().strip() or None

        def worker():
            try:
                result = run_sort(
                    source=source.resolve(),
                    dest_root=dest_root,
                    confidence=self.conf_var.get(),
                    country=country,
                    region=region,
                    move=self.move_var.get(),
                    dry_run=self.dry_var.get(),
                    verbose=False,
                    log=log,
                    subfolders=self.subfolders_var.get(),
                    sharpness=self.sharpness_var.get(),
                    classifier_backend="speciesnet",
                    dedupe_exact=self.dedupe_var.get(),
                    recursive=self.recursive_var.get(),
                    use_exif_timestamps=self.exif_var.get(),
                    event_window_seconds=0,
                    device=self._device_value(),
                    report_csv=(dest_root / "_sort_report.csv") if self.csv_var.get() else None,
                    progress_callback=lambda v: self._q.put(("progress", v)),
                    preview_callback=self._on_preview_candidate,
                    status_callback=lambda s: self._q.put(("status", s)),
                    cancel_event=self._cancel_event,
                )
                self._q.put(("result", result))
                self._q.put(("done", "ok"))
            except Cancelled:
                self._q.put(("log", "Run cancelled."))
                self._q.put(("done", "cancelled"))
            except Exception as e:
                log.exception("Unexpected error")
                self._q.put(("error", str(e)))
                self._q.put(("done", "error"))

        threading.Thread(target=worker, daemon=True).start()

    def run(self):
        self.root.mainloop()
