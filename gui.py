# File: gui.py
#
# Complete, top-level GUI for the Video Converter app (tkinter).
# - dynamic parameter sliders per style (reads STYLE_PARAMS from filters.py)
# - preview producer/consumer using a small preview_queue to avoid black flashes
# - overlays & templates management
# - conversion worker with progress/ETA via ui_queue
# - automatic window icon load from "DreamMachine.ico" in the same folder (if present)
#
import os
import re
import time
import threading
import queue
import math
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from PIL import Image, ImageTk, ImageEnhance, ImageStat, ImageDraw
from typing import List, Optional

from filters import (
    apply_style_to_frame,
    AVAILABLE_STYLES,
    face_overlay_requires_overlay,
    style_transfer_requires_template,
    STYLE_PARAMS,
    get_styles_for_engine,
)
from utils import (
    human_seconds,
    read_video_properties,
    get_app_data_dir,
    ensure_app_subdir,
    load_settings,
    save_settings,
    load_recent,
    add_recent,
    load_recent_kind,
    add_recent_kind,
    save_recent_kind,
    open_folder,
    open_path,
)
from core.engine import get_engine
from core.cutout import CutoutSession, export_rgba

from app.diagnostics import system_summary
# thread-safe queue keys
_PROGRESS = "progress"
_STATUS = "status"
_ETA = "eta"

class VideoConverterGUI:
    def __init__(self, root_title="Dream Machine"):
        self.root = tk.Tk()
        self.root.title(root_title)
        self.root.geometry("1280x720")
        self.root.minsize(960, 640)

        # Background layer bookkeeping
        self._theme_bg_label = None
        self._bg_source_image = None
        self._bg_source_path = None
        self._bg_photo = None
        self._bg_last_size = (0, 0)
        self._bg_render_image = None
        self._has_theme_background = False
        self._theme_anim_after = None
        self._theme_anim_phase = 0.0
        self._theme_anim_mode = None
        self._active_theme = "night"
        self._bg_generated_mode = None
        self._bg_generated_seed = None
        self._bg_generated_base = None
        self.kf_bar_color = "#101010"
        self._user_theme_keys = {
            "user 1": "theme_user1_path",
            "user 2": "theme_user2_path",
            "user 3": "theme_user3_path",
        }
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
        except Exception:
            script_dir = os.getcwd()
        self.assets_dir = os.path.join(script_dir, "assets")

        # Theme state
        self.nightmode = tk.BooleanVar(value=True)  # kept for compatibility with some checks
        self.theme_name = tk.StringVar(value="Night")

        # Default (day) colors
        self.day_bg = "#FFFFFF"
        self.day_fg = "#000000"
        # Night colors
        self.night_bg = "#000000"
        self.night_fg = "#FFFFFF"
        # Slightly different panels for depth
        self.day_panel_bg = "#F6F6F6"
        self.night_panel_bg = "#111111"

        # Buttons and entry backgrounds
        self.day_btn_bg = "#EDEDED"
        self.night_btn_bg = "#222222"
        self.day_entry_bg = "#FFFFFF"
        self.night_entry_bg = "#0d0d0d"
        self.base_themes = [
            "Day","Night","Nacht","Robot","Ocean","Forest","Purple","HiContrast",
            "Solarized","Dracula","Nord","Monokai","Sunset","Pastel",
            "Matrix","Cyberpunk","Slate","Mint"
        ]
        self.user_themes = ["User 1","User 2","User 3"]
        self.picture_themes = []
        try:
            anim_speed = float(self.settings.get("theme_anim_speed", 1.0))
        except Exception:
            anim_speed = 1.0
        self.theme_anim_speed = tk.DoubleVar(value=max(0.1, min(5.0, anim_speed)))
        self.generated_theme_modes = {
            "Breathing Gradient": "gradient",
            "Hue Drift": "hueshift",
            "Noise Overlay": "noise",
        }
        self.generated_themes = list(self.generated_theme_modes.keys())

        # Keep reference for app icon to avoid GC
        self.app_icon = None

        # Mirror / Flip flags (used for preview + conversion)
        self.mirror_enabled = tk.BooleanVar(value=False)
        self.flip_enabled = tk.BooleanVar(value=False)
        self.reverse_enabled = tk.BooleanVar(value=False)
        self.rotate_enabled = tk.BooleanVar(value=False)
        self._collapsible_sections = {}

        # Style helper
        self.style = ttk.Style()
        try:
            # prefer default theme for more consistent styling behavior
            self.style.theme_use('default')
        except Exception:
            pass

        # App data dirs and lightweight settings (for future expansion)
        try:
            self.app_dir = get_app_data_dir()
            self.snapshots_dir = ensure_app_subdir("snapshots")
            self.presets_dir = ensure_app_subdir("presets")
            self.output_default_dir = ensure_app_subdir("output")
            self.logs_dir = ensure_app_subdir("logs")
            self.tmp_dir = ensure_app_subdir("temp")
            self.themes_dir = ensure_app_subdir("themes")
        except Exception:
            # on failure, fall back to cwd
            self.app_dir = os.getcwd()
            fallback_dir = os.getcwd()
            self.snapshots_dir = self.presets_dir = self.output_default_dir = self.logs_dir = self.tmp_dir = fallback_dir
            self.themes_dir = fallback_dir
        try:
            self.picture_themes = self._discover_picture_themes()
        except Exception:
            if "Space" not in self.picture_themes:
                self.picture_themes.append("Space")

        # Load and keep simple settings (non-fatal if unreadable)
        try:
            self.settings = load_settings() or {}
        except Exception:
            self.settings = {}
        # Apply persisted theme if available
        try:
            self.theme_name.set(self.settings.get("theme", "Night"))
        except Exception:
            pass

        # State
        self.video_path = None
        self.cutout_session = None
        self.cutout_editor = None
        self.overlays = []          # list of overlay file paths (png)
        self.templates = []         # list of style-transfer template files (jpg/png)
        self.selected_style = tk.StringVar(value=AVAILABLE_STYLES[0] if AVAILABLE_STYLES else "")
        self.output_path = None
        # Optional output dir override (default behavior unchanged when None)
        self.output_dir = self.settings.get("last_output_dir") or None
        self.current_project_path = None
        self.export_basename = tk.StringVar(value=self.settings.get("export_basename", ""))

        # Preview FPS (persisted)
        try:
            default_preview_fps = int(self.settings.get("preview_fps", 12))
        except Exception:
            default_preview_fps = 12
        self.preview_fps = tk.IntVar(value=max(4, min(default_preview_fps, 30)))
        self.preview_fps_value = int(self.preview_fps.get())
        self._preview_delay = 1.0 / max(4.0, float(self.preview_fps_value))
        self._preview_buffer_len = max(1, min(24, int(self.preview_fps_value)))
        self._preview_buffer_resize = False
        try:
            scale_default = int(self.settings.get("preview_scale", 100))
        except Exception:
            scale_default = 100
        self.preview_scale = tk.IntVar(value=max(25, min(100, scale_default)))
        self._preview_scale_factor = max(0.25, min(1.0, self.preview_scale.get() / 100.0))

        # Engine selection and VRAM
        self.engine_name = tk.StringVar(value=self.settings.get("engine", "OpenCV"))
        self.use_vram = tk.BooleanVar(value=bool(self.settings.get("use_vram", False)))
        self.engine = get_engine(self.engine_name.get(), use_vram=self.use_vram.get())

        # Remember last-used directories for file dialogs
        self.last_video_dir = self.settings.get("last_video_dir")
        self.last_overlay_dir = self.settings.get("last_overlay_dir")
        self.last_template_dir = self.settings.get("last_template_dir")
        self.last_snapshot_dir = self.settings.get("last_snapshot_dir") or self.snapshots_dir

        # Parameter storage: { param_key: tk.Variable }
        self.param_vars = {}
        self.current_param_widgets = []
        self.keyframes = []
        self.keyframe_clipboard = None

        # For preview (producer/consumer)
        self.preview_queue = queue.Queue(maxsize=4)   # small buffer for preview PIL images
        self.preview_image_tk = None                  # holds the PhotoImage used on the canvas (prevent GC)
        self.preview_image_id = None                  # canvas image id (so we update instead of deleting/creating)
        self.stop_preview = False
        self.last_preview_pil = None
        self.preview_placeholder_tk = None
        self.last_action_text = tk.StringVar(value="Ready")
        # Timeline / scrub state
        self.total_frames = 0
        self.scrub_request = None  # when set by UI, preview worker seeks to this frame index

        # Queue for thread -> UI communication (progress/status)
        self.ui_queue = queue.Queue()

        # ROI state variables
        self.roi_mode = tk.StringVar(value="None")  # None | Mask | Rectangle
        self.roi_mask_path = tk.StringVar(value="")
        self.roi_mask_video_path = tk.StringVar(value="")
        self.roi_rect_x = tk.IntVar(value=0)
        self.roi_rect_y = tk.IntVar(value=0)
        self.roi_rect_w = tk.IntVar(value=0)
        self.roi_rect_h = tk.IntVar(value=0)
        self.roi_feather = tk.IntVar(value=0)
        self._roi_mask_img = None
        self._roi_cache = { 'size': None, 'mask': None }
        # Color key mask params
        self.roi_ck_r = tk.IntVar(value=0)
        self.roi_ck_g = tk.IntVar(value=255)
        self.roi_ck_b = tk.IntVar(value=0)
        self.roi_ck_tol = tk.IntVar(value=30)
        self.roi_ck_invert = tk.BooleanVar(value=False)
        try:
            preview_opacity = float(self.settings.get("roi_preview_opacity", 0.35))
        except Exception:
            preview_opacity = 0.35
        self.roi_preview_opacity = tk.DoubleVar(value=max(0.0, min(1.0, preview_opacity)))
        try:
            face_min = int(self.settings.get("roi_face_min", 48))
        except Exception:
            face_min = 48
        self.roi_face_min_size = tk.IntVar(value=max(16, min(512, face_min)))
        try:
            person_scale = float(self.settings.get("roi_person_scale", 1.05))
        except Exception:
            person_scale = 1.05
        self.roi_person_scale = tk.DoubleVar(value=max(1.01, min(1.5, person_scale)))
        try:
            person_stride = int(self.settings.get("roi_person_stride", 8))
        except Exception:
            person_stride = 8
        self.roi_person_stride = tk.IntVar(value=max(4, min(32, person_stride)))
        self.roi_poly_shapes = []
        self.roi_preview_enabled = tk.BooleanVar(value=bool(self.settings.get("roi_preview_enabled", True)))
        self._roi_detection_cache = {}

        # Batch queue state
        self.batch_items = []
        self.batch_preset_path = tk.StringVar(value="")
        self.batch_use_preset_engine = tk.BooleanVar(value=False)

        # Simple audio state
        self.mux_audio = tk.BooleanVar(value=bool(self.settings.get("mux_audio", False)))
        try:
            audio_volume = float(self.settings.get("audio_volume", 1.0))
        except Exception:
            audio_volume = 1.0
        audio_volume = max(0.0, min(2.0, audio_volume))
        self.audio_volume = tk.DoubleVar(value=audio_volume)
        self.audio_volume_percent = tk.DoubleVar(value=audio_volume * 100.0)
        self.last_audio_dir = self.settings.get("last_audio_dir")
        music_path = self.settings.get("music_track", "")
        try:
            music_volume = float(self.settings.get("music_volume", 0.6))
        except Exception:
            music_volume = 0.6
        music_volume = max(0.0, min(2.0, music_volume))
        try:
            music_offset = float(self.settings.get("music_offset", 0.0))
        except Exception:
            music_offset = 0.0
        self.music_path = tk.StringVar(value=music_path or "")
        self.music_volume = tk.DoubleVar(value=music_volume)
        self.music_volume_percent = tk.DoubleVar(value=music_volume * 100.0)
        self.music_offset = tk.DoubleVar(value=music_offset)

        # Autosave / project management
        self.last_project_dir = self.settings.get("last_project_dir")
        self.project_dirty = False
        self.autosave_interval_ms = 60000
        self.autosave_path = os.path.join(self.tmp_dir, "autosave_project.json") if hasattr(self, "tmp_dir") else os.path.join(os.getcwd(), "autosave_project.json")
        self._autosave_after_id = None
        # Build UI
        self._build_ui()

        # Apply initial theme
        self.apply_theme()
        try:
            self.root.bind("<Configure>", self._on_root_configure, add="+")
        except Exception:
            pass

        # periodic system info refresh
        try:
            self._periodic_sysinfo()
        except Exception:
            pass

        # Try to auto-load DreamMachine.ico from the same directory as this file
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
        except Exception:
            script_dir = os.getcwd()
        icon_path = os.path.join(script_dir, "DreamMachine.ico")
        # If the file exists, set it; ignore silently if not found
        if os.path.exists(icon_path):
            try:
                self.load_app_icon(icon_path)
            except Exception as e:
                print("Icon load failed:", e)

    def _discover_picture_themes(self) -> List[str]:
        discovered: List[str] = []
        seen = set()
        search_dirs = []
        for candidate in (getattr(self, "assets_dir", None), getattr(self, "themes_dir", None)):
            if candidate and os.path.isdir(candidate):
                search_dirs.append(candidate)
        valid_ext = (".png", ".jpg", ".jpeg", ".bmp", ".gif")
        for directory in search_dirs:
            try:
                filenames = os.listdir(directory)
            except Exception:
                continue
            for fname in filenames:
                lower = fname.lower()
                if not lower.startswith("theme_") or not lower.endswith(valid_ext):
                    continue
                name_part = lower[len("theme_"):]
                if "_background" in name_part:
                    name_part = name_part[: name_part.index("_background")]
                else:
                    name_part = os.path.splitext(name_part)[0]
                if not name_part:
                    continue
                display = name_part.replace("_", " ").strip()
                if not display:
                    continue
                display_title = display.title()
                if display_title.lower() in (u.lower() for u in self.user_themes):
                    continue
                if display_title.lower() == "space":
                    key = "space"
                else:
                    key = display_title.lower()
                if key not in seen:
                    seen.add(key)
                    discovered.append(display_title)
        if "Space" not in discovered:
            space_path = os.path.join(self.assets_dir, "theme_space_background.jpeg")
            if os.path.exists(space_path):
                discovered.insert(0, "Space")
        else:
            discovered.sort(key=lambda n: (0 if n == "Space" else 1, n.lower()))
        return discovered

    def _refresh_theme_options(self):
        try:
            self.picture_themes = self._discover_picture_themes()
        except Exception:
            pass
        values = list(dict.fromkeys(self.base_themes + self.generated_themes + self.picture_themes + self.user_themes))
        current = self.theme_name.get()
        if current and current not in values:
            values.append(current)
        try:
            self.theme_combo.configure(values=values)
        except Exception:
            pass

    def _hex_to_rgb(self, value: str):
        try:
            value = value.lstrip("#")
            if len(value) == 6:
                return tuple(int(value[i:i+2], 16) for i in (0, 2, 4))
        except Exception:
            pass
        return (32, 32, 32)

    def _rgb_to_hex(self, rgb):
        try:
            r, g, b = [max(0, min(255, int(v))) for v in rgb]
            return f"#{r:02x}{g:02x}{b:02x}"
        except Exception:
            return "#101010"

    def _on_theme_anim_speed_change(self):
        try:
            speed = max(0.1, min(5.0, float(self.theme_anim_speed.get() or 1.0)))
            self.theme_anim_speed.set(speed)
            if hasattr(self, "theme_speed_label"):
                self.theme_speed_label.configure(text=f"{speed:.1f}x")
            self.settings["theme_anim_speed"] = speed
            save_settings(self.settings)
        except Exception:
            pass

    def _create_section(
        self,
        parent,
        title: str,
        padding=(8, 8),
        container_pack=None,
        body_pack=None,
        collapsed=False,
    ):
        if container_pack is None:
            container_pack = {"fill": "x", "pady": (0, 10)}
        if body_pack is None:
            body_pack = {"fill": "x"}
        container = ttk.Frame(parent, style="Custom.TFrame")
        container.pack(**container_pack)
        header = ttk.Frame(container, style="Custom.SectionHeader.TFrame")
        header.pack(fill="x")
        indicator = ttk.Label(header, text="v" if not collapsed else ">", style="Custom.SectionHeader.TLabel")
        indicator.pack(side="left")
        label = ttk.Label(header, text=title, style="Custom.SectionHeader.TLabel")
        label.pack(side="left", padx=(4, 0))
        header.configure(cursor="hand2")
        label.configure(cursor="hand2")
        indicator.configure(cursor="hand2")
        body = ttk.Frame(container, padding=padding, style="Custom.SectionBody.TFrame")
        state = {"collapsed": collapsed, "body_pack": dict(body_pack), "title": title}

        def _pack_body():
            body.pack_forget()
            body.pack(**state["body_pack"])

        def toggle(event=None):
            state["collapsed"] = not state["collapsed"]
            if state["collapsed"]:
                body.pack_forget()
                indicator.configure(text=">")
            else:
                _pack_body()
                indicator.configure(text="v")

        header.bind("<Button-1>", toggle)
        label.bind("<Button-1>", toggle)
        indicator.bind("<Button-1>", toggle)
        body.pack(**body_pack)
        section_id = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
        self._collapsible_sections[section_id] = {
            "container": container,
            "body": body,
            "indicator": indicator,
            "state": state,
            "toggle": toggle,
        }
        return container, body

    def toggle_section(self, section_id: str, collapse: Optional[bool] = None):
        if not section_id:
            return
        key = section_id.lower()
        info = self._collapsible_sections.get(key)
        if not info:
            return
        state = info["state"]
        if collapse is None:
            info["toggle"]()
            return
        desired = bool(collapse)
        if bool(state["collapsed"]) != desired:
            info["toggle"]()

    def _build_ui(self):
        # Using custom ttk styles when creating frames/labelframes so we can fully control panel color
        # Left / Right layout via resizable paned window
        if self._theme_bg_label is None:
            self._theme_bg_label = tk.Label(self.root)
            self._theme_bg_label.place(x=0, y=0, relwidth=1, relheight=1)
            self._theme_bg_label.lower()
        self.main_paned = ttk.Panedwindow(self.root, orient="horizontal", style="Custom.TPanedwindow")
        self.main_paned.pack(fill="both", expand=True)
        try:
            self.main_paned.lift()
        except Exception:
            pass
        self.left_panel_min_width = 260

        # Left panel: controls (scrollable)
        left_container = ttk.Frame(self.main_paned, style="Custom.TFrame")
        self.main_paned.add(left_container, weight=1)
        self.left_canvas = tk.Canvas(left_container, bg="#111", highlightthickness=0, width=320, height=600)
        self.left_canvas.pack(side="left", fill="both", expand=True)
        self.left_scrollbar = ttk.Scrollbar(left_container, orient="vertical", command=self.left_canvas.yview)
        self.left_scrollbar.pack(side="right", fill="y")
        self.left_canvas.configure(yscrollcommand=self.left_scrollbar.set)
        left = ttk.Frame(self.left_canvas, padding=(10,10), style="Custom.TFrame")
        self.left_canvas_window = self.left_canvas.create_window((0, 0), window=left, anchor="nw")

        def _update_scrollregion(event=None):
            try:
                self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all"))
            except Exception:
                pass
        left.bind("<Configure>", _update_scrollregion)
        # Mouse wheel support
        def _on_mousewheel(event):
            try:
                delta = event.delta
                if delta == 0:
                    return
                self.left_canvas.yview_scroll(int(-1 * (delta/120)), "units")
            except Exception:
                pass
        self.left_canvas.bind_all("<MouseWheel>", _on_mousewheel)
        # Linux scroll
        self.left_canvas.bind_all("<Button-4>", lambda e: self.left_canvas.yview_scroll(-1, "units"))
        self.left_canvas.bind_all("<Button-5>", lambda e: self.left_canvas.yview_scroll(1, "units"))

        # Theme & appearance
        _, theme_section = self._create_section(left, "Theme & Appearance")
        theme_section.columnconfigure(1, weight=1)
        theme_row = ttk.Frame(theme_section, style="Custom.TFrame")
        theme_row.grid(row=0, column=0, columnspan=2, sticky="we", pady=(0,6))
        ttk.Label(theme_row, text="Theme:", style="Custom.TLabel").pack(side="left", padx=(0,6))
        theme_values = list(dict.fromkeys(self.base_themes + self.generated_themes + self.picture_themes + self.user_themes))
        current_theme = self.theme_name.get()
        if current_theme and current_theme not in theme_values:
            theme_values.append(current_theme)
        self.theme_combo = ttk.Combobox(
            theme_row,
            values=theme_values,
            textvariable=self.theme_name,
            state="readonly",
            width=12,
            style="Custom.TCombobox"
        )
        self.theme_combo.pack(side="left", anchor="w")
        self.theme_combo.bind("<<ComboboxSelected>>", lambda e: self.on_theme_change())
        self._refresh_theme_options()

        anim_frame = ttk.Frame(theme_section, style="Custom.TFrame")
        anim_frame.grid(row=1, column=0, columnspan=2, sticky="we", pady=(0,6))
        ttk.Label(anim_frame, text="Theme speed:", style="Custom.TLabel").pack(side="left")
        self.theme_speed_scale = tk.Scale(
            anim_frame,
            from_=0.1,
            to=3.0,
            orient="horizontal",
            resolution=0.1,
            length=140,
            showvalue=False,
            variable=self.theme_anim_speed,
            command=lambda _=None: self._on_theme_anim_speed_change(),
        )
        self.theme_speed_scale.pack(side="left", padx=(8, 0))
        self.theme_speed_label = ttk.Label(anim_frame, text=f"{self.theme_anim_speed.get():.1f}x", style="Custom.TLabel")
        self.theme_speed_label.pack(side="left", padx=(6, 0))
        self._on_theme_anim_speed_change()

        self.theme_bg_btn = ttk.Button(theme_section, text="Theme Background...", command=self.choose_theme_background, style="Custom.TButton")
        self.theme_bg_btn.grid(row=2, column=0, sticky="w")
        self._refresh_theme_options()
        self._update_theme_bg_button_state()

        # Video load
        _, vid_frame = self._create_section(left, "Source Video")
        vid_frame.columnconfigure(1, weight=1)
        self.load_vid_btn = ttk.Button(vid_frame, text="Load Video", command=self.load_video, style="Custom.TButton")
        self.load_vid_btn.grid(row=0, column=0, sticky="w")
        self.vid_label = ttk.Label(vid_frame, text="No file loaded", width=40, style="Custom.TLabel")
        self.vid_label.grid(row=0, column=1, padx=(8,0))
        # Recent files quick select
        try:
            self.recent_files = load_recent()
        except Exception:
            self.recent_files = []
        self.recent_var = tk.StringVar(value=self.recent_files[0] if self.recent_files else "")
        recent_label = ttk.Label(vid_frame, text="Recent:", style="Custom.TLabel")
        recent_label.grid(row=1, column=0, pady=(6,0), sticky="w")
        self.recent_combo = ttk.Combobox(vid_frame, values=self.recent_files, textvariable=self.recent_var, state="readonly", width=36, style="Custom.TCombobox")
        self.recent_combo.grid(row=1, column=1, padx=(8,0), pady=(6,0), sticky="w")
        self.recent_combo.bind("<<ComboboxSelected>>", lambda e: self.load_video_from_recent())
        transform_row = ttk.Frame(vid_frame, style="Custom.TFrame")
        transform_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8,0))
        self.mirror_btn = ttk.Button(transform_row, text="Mirror: OFF", command=self.toggle_mirror, style="Custom.TButton")
        self.mirror_btn.pack(side="left")
        self.flip_btn = ttk.Button(transform_row, text="Flip: OFF", command=self.toggle_flip, style="Custom.TButton")
        self.flip_btn.pack(side="left", padx=(8,0))
        self.rotate_btn = ttk.Button(transform_row, text="Rotate 90°: OFF", command=self.toggle_rotate, style="Custom.TButton")
        self.rotate_btn.pack(side="left", padx=(8,0))
        self.reverse_btn = ttk.Button(transform_row, text="Reverse: OFF", command=self.toggle_reverse, style="Custom.TButton")
        self.reverse_btn.pack(side="left", padx=(8,0))

        _, project_frame = self._create_section(
            left,
            "Project",
            body_pack={"fill": "both", "expand": True},
        )
        self.project_tabs = ttk.Notebook(project_frame, style="Custom.TNotebook")
        self.project_tabs.pack(fill="both", expand=True)

        proj_actions = ttk.Frame(self.project_tabs, style="Custom.TFrame")
        self.project_tabs.add(proj_actions, text="Actions")
        ttk.Button(proj_actions, text="New Project...", command=self.new_project, style="Custom.TButton").pack(fill="x", pady=(0,6))
        ttk.Button(proj_actions, text="Save Project...", command=self.save_project, style="Custom.TButton").pack(fill="x", pady=(0,6))
        ttk.Button(proj_actions, text="Load Project...", command=self.load_project, style="Custom.TButton").pack(fill="x", pady=(0,6))
        ttk.Button(proj_actions, text="Clear Project", command=lambda: self.clear_project(confirm=True), style="Custom.TButton").pack(fill="x")

        proj_recent = ttk.Frame(self.project_tabs, style="Custom.TFrame")
        self.project_tabs.add(proj_recent, text="Recent")
        self.recent_projects_list = tk.Listbox(proj_recent, height=6, width=36, activestyle="none", highlightthickness=0)
        self.recent_projects_list.pack(fill="both", expand=True)
        self.recent_projects_list.bind("<Double-Button-1>", lambda e: self.load_project_from_recent())
        rec_btn_bar = ttk.Frame(proj_recent, style="Custom.TFrame")
        rec_btn_bar.pack(fill="x", pady=(6,0))
        ttk.Button(rec_btn_bar, text="Open Selected", command=self.load_project_from_recent, style="Custom.TButton").pack(side="left")
        ttk.Button(rec_btn_bar, text="Remove Selected", command=self.remove_recent_project, style="Custom.TButton").pack(side="left", padx=(6,0))
        ttk.Button(rec_btn_bar, text="Refresh", command=self.refresh_recent_projects, style="Custom.TButton").pack(side="left", padx=(6,0))

        # Overlays (for Face Overlay)
        _, overlay_frame = self._create_section(left, "Overlays (Face)")
        self.load_overlay_btn = ttk.Button(overlay_frame, text="Add Overlay(s) (PNG)", command=self.load_overlays, style="Custom.TButton")
        self.load_overlay_btn.grid(row=0, column=0, sticky="w")
        self.overlay_listbox = tk.Listbox(overlay_frame, height=5, width=40, selectmode="browse", activestyle="none", highlightthickness=0)
        self.overlay_listbox.grid(row=1, column=0, columnspan=2, pady=(6,0), sticky="w")
        self.remove_overlay_btn = ttk.Button(overlay_frame, text="Remove Selected", command=self.remove_selected_overlay, style="Custom.TButton")
        self.remove_overlay_btn.grid(row=2, column=0, pady=(6,0), sticky="w")
        # Recent Overlays
        self.recent_overlays = load_recent_kind("overlays")
        self.recent_overlay_var = tk.StringVar(value=self.recent_overlays[0] if self.recent_overlays else "")
        rolbl = ttk.Label(overlay_frame, text="Recent:", style="Custom.TLabel")
        rolbl.grid(row=3, column=0, sticky="w", pady=(6,0))
        self.recent_overlay_combo = ttk.Combobox(overlay_frame, values=self.recent_overlays, textvariable=self.recent_overlay_var, state="readonly", width=36, style="Custom.TCombobox")
        self.recent_overlay_combo.grid(row=3, column=1, padx=(6,0), sticky="w", pady=(6,0))
        self.recent_overlay_combo.bind("<<ComboboxSelected>>", lambda e: self.add_overlay_from_recent())

        # Style templates (for Style Transfer)
        _, template_frame = self._create_section(left, "Style Templates (Style Transfer)")
        self.load_template_btn = ttk.Button(template_frame, text="Add Template(s) (JPG/PNG)", command=self.load_templates, style="Custom.TButton")
        self.load_template_btn.grid(row=0, column=0, sticky="w")
        self.template_listbox = tk.Listbox(template_frame, height=4, width=40, selectmode="browse", activestyle="none", highlightthickness=0)
        self.template_listbox.grid(row=1, column=0, columnspan=2, pady=(6,0), sticky="w")
        self.remove_template_btn = ttk.Button(template_frame, text="Remove Selected", command=self.remove_selected_template, style="Custom.TButton")
        self.remove_template_btn.grid(row=2, column=0, pady=(6,0), sticky="w")
        # Recent Templates
        self.recent_templates = load_recent_kind("templates")
        self.recent_template_var = tk.StringVar(value=self.recent_templates[0] if self.recent_templates else "")
        rtlbl = ttk.Label(template_frame, text="Recent:", style="Custom.TLabel")
        rtlbl.grid(row=3, column=0, sticky="w", pady=(6,0))
        self.recent_template_combo = ttk.Combobox(template_frame, values=self.recent_templates, textvariable=self.recent_template_var, state="readonly", width=36, style="Custom.TCombobox")
        self.recent_template_combo.grid(row=3, column=1, padx=(6,0), sticky="w", pady=(6,0))
        self.recent_template_combo.bind("<<ComboboxSelected>>", lambda e: self.add_template_from_recent())

        # ROI controls
        _, roi_frame = self._create_section(left, "Region of Interest (ROI)")
        ttk.Label(roi_frame, text="Mode:", style="Custom.TLabel").grid(row=0, column=0, sticky="w")
        self.roi_mode_combo = ttk.Combobox(
            roi_frame,
            values=["None","Mask","Rectangle","Polyline","VideoMask","ColorKey","AutoFace","AutoPerson","SmartCutout"],
            textvariable=self.roi_mode,
            state="readonly",
            width=14,
            style="Custom.TCombobox",
        )
        self.roi_mode_combo.grid(row=0, column=1, sticky="w")
        # Mask controls
        self.roi_mask_btn = ttk.Button(roi_frame, text="Load Mask (PNG)", command=self.load_roi_mask, style="Custom.TButton")
        self.roi_mask_btn.grid(row=1, column=0, sticky="w", pady=(6,0))
        self.roi_mask_label = ttk.Label(roi_frame, text="No mask", style="Custom.TLabel")
        self.roi_mask_label.grid(row=1, column=1, sticky="w", padx=(6,0))
        # Video mask controls
        self.roi_mask_video_btn = ttk.Button(roi_frame, text="Load Mask Video (MP4)", command=self.load_roi_mask_video, style="Custom.TButton")
        self.roi_mask_video_btn.grid(row=2, column=0, sticky="w", pady=(6,0))
        self.roi_mask_video_label = ttk.Label(roi_frame, text="No video mask", style="Custom.TLabel")
        self.roi_mask_video_label.grid(row=2, column=1, sticky="w", padx=(6,0))
        # Rectangle controls
        ttk.Label(roi_frame, text="Rect x,y,w,h:", style="Custom.TLabel").grid(row=3, column=0, sticky="w", pady=(6,0))
        rect_frame = ttk.Frame(roi_frame, style="Custom.TFrame")
        rect_frame.grid(row=3, column=1, sticky="w", pady=(6,0))
        tk.Spinbox(rect_frame, from_=0, to=99999, width=6, textvariable=self.roi_rect_x).pack(side="left")
        tk.Spinbox(rect_frame, from_=0, to=99999, width=6, textvariable=self.roi_rect_y).pack(side="left")
        tk.Spinbox(rect_frame, from_=0, to=99999, width=6, textvariable=self.roi_rect_w).pack(side="left")
        tk.Spinbox(rect_frame, from_=0, to=99999, width=6, textvariable=self.roi_rect_h).pack(side="left")
        ttk.Label(roi_frame, text="Feather(px):", style="Custom.TLabel").grid(row=4, column=0, sticky="w", pady=(6,0))
        tk.Spinbox(roi_frame, from_=0, to=512, width=6, textvariable=self.roi_feather).grid(row=4, column=1, sticky="w", pady=(6,0))
        # Polyline controls
        poly_frame = ttk.Frame(roi_frame, style="Custom.TFrame")
        poly_frame.grid(row=5, column=0, columnspan=2, sticky="we", pady=(6,0))
        ttk.Label(poly_frame, text="Polylines:", style="Custom.TLabel").grid(row=0, column=0, sticky="w")
        self.roi_poly_listbox = tk.Listbox(poly_frame, height=3, width=32, activestyle="none", highlightthickness=0)
        self.roi_poly_listbox.grid(row=1, column=0, columnspan=3, sticky="we", pady=(2,0))
        ttk.Button(poly_frame, text="Add", command=self.add_polyline_roi, style="Custom.TButton").grid(row=2, column=0, sticky="w", pady=(4,0))
        ttk.Button(poly_frame, text="Edit", command=self.edit_polyline_roi, style="Custom.TButton").grid(row=2, column=1, sticky="w", padx=(6,0), pady=(4,0))
        ttk.Button(poly_frame, text="Remove", command=self.remove_polyline_roi, style="Custom.TButton").grid(row=2, column=2, sticky="w", padx=(6,0), pady=(4,0))
        # Color key controls
        ttk.Label(roi_frame, text="ColorKey R,G,B:", style="Custom.TLabel").grid(row=6, column=0, sticky="w", pady=(6,0))
        ck_frame = ttk.Frame(roi_frame, style="Custom.TFrame")
        ck_frame.grid(row=6, column=1, sticky="w", pady=(6,0))
        tk.Spinbox(ck_frame, from_=0, to=255, width=4, textvariable=self.roi_ck_r).pack(side="left")
        tk.Spinbox(ck_frame, from_=0, to=255, width=4, textvariable=self.roi_ck_g).pack(side="left")
        tk.Spinbox(ck_frame, from_=0, to=255, width=4, textvariable=self.roi_ck_b).pack(side="left")
        ttk.Label(roi_frame, text="Tolerance:", style="Custom.TLabel").grid(row=7, column=0, sticky="w")
        tk.Spinbox(roi_frame, from_=0, to=255, width=6, textvariable=self.roi_ck_tol).grid(row=7, column=1, sticky="w")
        ttk.Checkbutton(roi_frame, text="Invert", variable=self.roi_ck_invert, style="Custom.TCheckbutton").grid(row=8, column=0, sticky="w", pady=(6,0))
        # Auto detection controls
        detect_frame = ttk.Frame(roi_frame, style="Custom.TFrame")
        detect_frame.grid(row=9, column=0, columnspan=2, sticky="we", pady=(8,0))
        ttk.Button(detect_frame, text="Detect Faces ROI", command=self.detect_faces_roi, style="Custom.TButton").pack(side="left")
        ttk.Button(detect_frame, text="Detect Person ROI", command=self.detect_person_roi, style="Custom.TButton").pack(side="left", padx=(6,0))
        auto_frame = ttk.Frame(roi_frame, style="Custom.TFrame")
        auto_frame.grid(row=10, column=0, columnspan=2, sticky="we", pady=(6,0))
        ttk.Label(auto_frame, text="Face min(px):", style="Custom.TLabel").pack(side="left")
        tk.Spinbox(auto_frame, from_=16, to=256, width=5, textvariable=self.roi_face_min_size).pack(side="left", padx=(4,8))
        ttk.Label(auto_frame, text="DIS scale:", style="Custom.TLabel").pack(side="left")
        tk.Spinbox(auto_frame, from_=1.01, to=1.5, width=5, increment=0.01, textvariable=self.roi_person_scale).pack(side="left", padx=(4,8))
        ttk.Label(auto_frame, text="Stride:", style="Custom.TLabel").pack(side="left")
        tk.Spinbox(auto_frame, from_=4, to=32, width=4, textvariable=self.roi_person_stride).pack(side="left", padx=(4,0))
        # Preview overlay
        overlay_frame = ttk.Frame(roi_frame, style="Custom.TFrame")
        overlay_frame.grid(row=11, column=0, columnspan=2, sticky="we", pady=(6,0))
        ttk.Checkbutton(overlay_frame, text="Preview mask overlay", variable=self.roi_preview_enabled, command=self._on_roi_overlay_change, style="Custom.TCheckbutton").pack(side="left")
        ttk.Label(overlay_frame, text="Opacity:", style="Custom.TLabel").pack(side="left", padx=(6,0))
        self.roi_overlay_scale = tk.Scale(overlay_frame, from_=0, to=100, orient="horizontal", resolution=5, showvalue=False, length=120, command=lambda _=None: self._on_roi_overlay_change())
        self.roi_overlay_scale.pack(side="left", padx=(4,0))
        self.roi_overlay_scale.set(int(round(self.roi_preview_opacity.get()*100)))

        self.cutout_button = ttk.Button(roi_frame, text="Smart cutout / Tracking…", command=self.open_cutout_editor, style="Custom.TButton")
        self.cutout_button.grid(row=12, column=0, columnspan=2, sticky="w", pady=(8,0))

        # Batch queue controls
        _, batch_frame = self._create_section(left, "Batch Queue")
        ttk.Button(batch_frame, text="Add Videos...", command=self.batch_add_videos, style="Custom.TButton").grid(row=0, column=0, sticky="w")
        ttk.Button(batch_frame, text="Remove Selected", command=self.batch_remove_selected, style="Custom.TButton").grid(row=0, column=1, sticky="w", padx=(6,0))
        ttk.Button(batch_frame, text="Clear", command=self.batch_clear, style="Custom.TButton").grid(row=0, column=2, sticky="w", padx=(6,0))
        self.batch_listbox = tk.Listbox(batch_frame, height=5, width=40, selectmode="extended", activestyle="none", highlightthickness=0)
        self.batch_listbox.grid(row=1, column=0, columnspan=3, sticky="we", pady=(6,0))
        ttk.Button(batch_frame, text="Choose Preset...", command=self.batch_choose_preset, style="Custom.TButton").grid(row=2, column=0, sticky="w", pady=(6,0))
        self.batch_preset_label = ttk.Label(batch_frame, text="(none)", style="Custom.TLabel")
        self.batch_preset_label.grid(row=2, column=1, columnspan=2, sticky="w", pady=(6,0))
        ttk.Checkbutton(batch_frame, text="Use preset engine", variable=self.batch_use_preset_engine, style="Custom.TCheckbutton").grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Button(batch_frame, text="Run Batch", command=self.start_batch_thread, style="Custom.TButton").grid(row=4, column=0, sticky="w", pady=(8,0))

        # Models panel removed; bind thresholds via style params

        # Style selection
        _, style_frame = self._create_section(left, "Style / Filter", container_pack={"fill": "x", "pady": (0, 6)})
        self.style_combo = ttk.Combobox(style_frame, values=AVAILABLE_STYLES, textvariable=self.selected_style, state="readonly", width=28, style="Custom.TCombobox")
        self.style_combo.grid(row=0, column=0)
        self.style_combo.bind("<<ComboboxSelected>>", lambda e: self.on_style_change())

        # Style hint
        self.style_hint = ttk.Label(style_frame, text="Tip: Face Overlay needs at least one PNG overlay. Style Transfer needs a template image.", wraplength=220, style="Custom.TLabel")
        self.style_hint.grid(row=1, column=0, pady=(6,0))

        # Parameter frame with tabs (Params / Keyframes)
        _, params_frame = self._create_section(
            left,
            "Parameters",
            padding=(0, 0),
            container_pack={"fill": "x", "pady": (6, 10)},
            body_pack={"fill": "both", "expand": True},
        )
        self.params_notebook = ttk.Notebook(params_frame)
        self.params_notebook.pack(fill="both", expand=True)
        param_tab = ttk.Frame(self.params_notebook, style="Custom.TFrame")
        kf_tab = ttk.Frame(self.params_notebook, style="Custom.TFrame")
        self.params_notebook.add(param_tab, text="Params")
        self.params_notebook.add(kf_tab, text="Keyframes")
        # dynamic params container in Param tab
        self.params_container = ttk.Frame(param_tab, style="Custom.TFrame")
        self.params_container.pack(fill="x", padx=8, pady=8)
        # Keyframes tab UI
        kf_toolbar = ttk.Frame(kf_tab, style="Custom.TFrame")
        kf_toolbar.pack(fill="x", padx=8, pady=(8,4))
        ttk.Button(kf_toolbar, text="Add from current", command=self.add_keyframe_at_current, style="Custom.TButton").pack(side="left")
        ttk.Button(kf_toolbar, text="Replace selected", command=self.kf_replace_selected, style="Custom.TButton").pack(side="left", padx=(6,0))
        ttk.Button(kf_toolbar, text="Delete selected", command=self.kf_delete_selected, style="Custom.TButton").pack(side="left", padx=(6,0))
        ttk.Button(kf_toolbar, text="Jump to", command=self.kf_jump_to, style="Custom.TButton").pack(side="left", padx=(6,0))
        ttk.Label(kf_toolbar, text="Ease:", style="Custom.TLabel").pack(side="left", padx=(12,0))
        self.kf_ease = tk.StringVar(value="linear")
        ttk.Combobox(kf_toolbar, values=["linear","ease-in","ease-out","ease-in-out"], textvariable=self.kf_ease, state="readonly", width=12, style="Custom.TCombobox").pack(side="left")
        self.kf_list = tk.Listbox(kf_tab, height=6, width=38, selectmode="browse", activestyle="none", highlightthickness=0)
        self.kf_list.pack(fill="both", expand=False, padx=8, pady=(0,8))
        self.kf_list.bind('<<ListboxSelect>>', lambda e: self._on_kf_select())
        # Preset actions
        preset_bar = ttk.Frame(param_tab, style="Custom.TFrame")
        preset_bar.pack(fill="x", pady=(6,0))
        ttk.Button(preset_bar, text="Save Preset", command=self.save_params_preset, style="Custom.TButton").pack(side="left")
        ttk.Button(preset_bar, text="Load Preset", command=self.load_params_preset, style="Custom.TButton").pack(side="left", padx=(6,0))
        # initialize with current style list and params
        self.refresh_style_list()
        self.build_params_controls(self.selected_style.get())

        # Audio panel
        _, audio_frame = self._create_section(left, "Audio")
        self.mux_chk = ttk.Checkbutton(audio_frame, text="Include original audio", variable=self.mux_audio, command=self._on_mux_audio_toggled, style="Custom.TCheckbutton")
        self.mux_chk.grid(row=0, column=0, columnspan=2, sticky="w")
        orig_frame = ttk.Frame(audio_frame, style="Custom.TFrame")
        orig_frame.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6,0))
        ttk.Label(orig_frame, text="Original volume:", style="Custom.TLabel").pack(side="left")
        self.audio_volume_label = ttk.Label(orig_frame, text=f"{int(round(self.audio_volume.get()*100))}%", style="Custom.TLabel")
        self.audio_volume_label.pack(side="right")
        self.audio_volume_scale = tk.Scale(orig_frame, from_=0, to=200, orient="horizontal", resolution=5, showvalue=False, length=140, variable=self.audio_volume_percent, command=lambda _=None: self._on_audio_volume_change())
        self.audio_volume_scale.pack(side="right", padx=(6,0))
        self.audio_volume_scale.set(self.audio_volume_percent.get())
        ttk.Separator(audio_frame, orient="horizontal").grid(row=2, column=0, columnspan=2, sticky="we", pady=(8,6))
        ttk.Label(audio_frame, text="Music track:", style="Custom.TLabel").grid(row=3, column=0, sticky="w")
        music_btns = ttk.Frame(audio_frame, style="Custom.TFrame")
        music_btns.grid(row=3, column=1, sticky="e")
        ttk.Button(music_btns, text="Import...", command=self.load_music_track, style="Custom.TButton").pack(side="left")
        ttk.Button(music_btns, text="Clear", command=self.clear_music_track, style="Custom.TButton").pack(side="left", padx=(6,0))
        self.music_label_widget = ttk.Label(audio_frame, text=os.path.basename(self.music_path.get()) if self.music_path.get() else "(none)", style="Custom.TLabel")
        self.music_label_widget.grid(row=4, column=0, columnspan=2, sticky="w", pady=(2,0))
        music_vol_frame = ttk.Frame(audio_frame, style="Custom.TFrame")
        music_vol_frame.grid(row=5, column=0, columnspan=2, sticky="we", pady=(6,0))
        ttk.Label(music_vol_frame, text="Music volume:", style="Custom.TLabel").pack(side="left")
        self.music_volume_label = ttk.Label(music_vol_frame, text=f"{int(round(self.music_volume.get()*100))}%", style="Custom.TLabel")
        self.music_volume_label.pack(side="right")
        self.music_volume_scale = tk.Scale(music_vol_frame, from_=0, to=200, orient="horizontal", resolution=5, showvalue=False, length=140, variable=self.music_volume_percent, command=lambda _=None: self._on_music_volume_change())
        self.music_volume_scale.pack(side="right", padx=(6,0))
        self.music_volume_scale.set(self.music_volume_percent.get())
        music_opts = ttk.Frame(audio_frame, style="Custom.TFrame")
        music_opts.grid(row=6, column=0, columnspan=2, sticky="we", pady=(6,0))
        ttk.Label(music_opts, text="Music offset (s):", style="Custom.TLabel").pack(side="left")
        self.music_offset_entry = tk.Spinbox(music_opts, from_=-30.0, to=120.0, increment=0.1, width=6, textvariable=self.music_offset, command=self._on_music_offset_change)
        self.music_offset_entry.pack(side="left", padx=(4,0))
        ttk.Button(audio_frame, text="Export audio track…", command=self.export_audio_track, style="Custom.TButton").grid(row=7, column=0, columnspan=2, sticky="w", pady=(10,0))

        # Convert controls
        _, action_frame = self._create_section(left, "Convert")
        action_frame.columnconfigure(1, weight=1)
        self.convert_btn = ttk.Button(action_frame, text="Convert Video", command=self.start_conversion_thread, style="Custom.TButton")
        self.convert_btn.grid(row=0, column=0, sticky="w")
        self.stop_btn = ttk.Button(action_frame, text="Stop", command=self.request_stop, state="disabled", style="Custom.TButton")
        self.stop_btn.grid(row=0, column=1, padx=(8,0))

        # Extra two buttons requested: place them under Convert/Stop
        self.extra_btn1 = ttk.Button(action_frame, text="Preview Frame", command=self.extra_preview_frame, style="Custom.TButton")
        self.extra_btn1.grid(row=3, column=0, sticky="w", pady=(8,0))
        self.extra_btn2 = ttk.Button(action_frame, text="Reset Params", command=self.extra_reset_params, style="Custom.TButton")
        self.extra_btn2.grid(row=3, column=1, sticky="w", padx=(8,0), pady=(8,0))

        # Progress & ETA
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ttk.Progressbar(action_frame, variable=self.progress_var, maximum=100, length=220, style="Custom.Horizontal.TProgressbar")
        self.progress_bar.grid(row=1, column=0, columnspan=2, pady=(8,0))
        self.progress_label = ttk.Label(action_frame, text="0%", style="Custom.TLabel")
        self.progress_label.grid(row=2, column=0, sticky="w", pady=(4,0))
        self.eta_label = ttk.Label(action_frame, text="ETA: --", style="Custom.TLabel")
        self.eta_label.grid(row=2, column=1, sticky="e", pady=(4,0))

        # Optional Output Directory controls (keeps base behavior if untouched)
        self.output_dir_btn = ttk.Button(action_frame, text="Output Dir...", command=self.choose_output_dir, style="Custom.TButton")
        self.output_dir_btn.grid(row=4, column=0, sticky="w", pady=(8,0))
        outdir_display = self.output_dir if self.output_dir else "(same as source)"
        self.output_dir_label = ttk.Label(action_frame, text=outdir_display, style="Custom.TLabel")
        self.output_dir_label.grid(row=4, column=1, sticky="w", padx=(8,0), pady=(8,0))

        # Export format selector
        ttk.Label(action_frame, text="Format:", style="Custom.TLabel").grid(row=5, column=0, sticky="w", pady=(6,0))
        self.export_format = tk.StringVar(value=self.settings.get("export_format", "MP4 (H.264)"))
        self.format_combo = ttk.Combobox(action_frame, values=["MP4 (H.264)","AVI (MJPG)","PNG Frames","GIF","Transparent PNG (original)"], textvariable=self.export_format, state="readonly", width=18, style="Custom.TCombobox")
        self.format_combo.grid(row=5, column=1, sticky="w", padx=(8,0), pady=(6,0))
        ttk.Label(action_frame, text="Base name:", style="Custom.TLabel").grid(row=6, column=0, sticky="w", pady=(6,0))
        self.export_name_entry = ttk.Entry(action_frame, textvariable=self.export_basename, width=18)
        self.export_name_entry.grid(row=6, column=1, sticky="we", padx=(8,0), pady=(6,0))
        try:
            self.export_name_entry.bind("<KeyRelease>", lambda _=None: self._mark_dirty())
            self.export_name_entry.bind("<FocusOut>", self._on_export_basename_blur)
            self.export_name_entry.bind("<Return>", self._on_export_basename_commit)
            self.export_name_entry.bind("<Escape>", self._on_export_basename_commit)
        except Exception:
            pass

        # Engine switcher + VRAM
        eng_label = ttk.Label(action_frame, text="Engine:", style="Custom.TLabel")
        eng_label.grid(row=7, column=0, sticky="w", pady=(8,0))
        self.engine_combo = ttk.Combobox(action_frame, values=["OpenCV", "Torch"], textvariable=self.engine_name, state="readonly", width=18, style="Custom.TCombobox")
        self.engine_combo.grid(row=7, column=1, sticky="w", padx=(8,0), pady=(8,0))
        self.engine_combo.bind("<<ComboboxSelected>>", lambda e: self.on_engine_changed())
        self.vram_chk = ttk.Checkbutton(action_frame, text="Use VRAM (Torch)", variable=self.use_vram, command=self.on_use_vram_toggled, style="Custom.TCheckbutton")
        self.vram_chk.grid(row=8, column=0, columnspan=2, sticky="w")

        # Post-render action
        self.open_after = tk.BooleanVar(value=bool(self.settings.get("open_after", False)))
        self.open_after_chk = ttk.Checkbutton(action_frame, text="Open output folder after render", variable=self.open_after, style="Custom.TCheckbutton")
        self.open_after_chk.grid(row=9, column=0, columnspan=2, sticky="w")
        # Diagnostics
        self.diag_btn = ttk.Button(action_frame, text="Diagnostics", command=self.show_diagnostics, style="Custom.TButton")
        self.diag_btn.grid(row=10, column=0, sticky="w", pady=(6,0))
        # Open last output file
        self.open_file_btn = ttk.Button(action_frame, text="Open last output", command=self.open_last_output, style="Custom.TButton")
        self.open_file_btn.grid(row=10, column=1, sticky="w", padx=(8,0))
        self.open_file_btn.configure(state="disabled")

        # Benchmark toggle and mini view
        self.bench_enabled = tk.BooleanVar(value=False)
        self.bench_chk = ttk.Checkbutton(action_frame, text="Benchmark", variable=self.bench_enabled, style="Custom.TCheckbutton")
        self.bench_chk.grid(row=11, column=0, columnspan=2, sticky="w")
        self.bench_label = ttk.Label(action_frame, text="Bench: -- ms | avg -- ms | -- FPS", style="Custom.TLabel")
        self.bench_label.grid(row=12, column=0, columnspan=2, sticky="w")
        # Start render from current scrub position
        self.start_from_scrub = tk.BooleanVar(value=False)
        self.start_from_scrub_chk = ttk.Checkbutton(action_frame, text="Start at current timeline position", variable=self.start_from_scrub, style="Custom.TCheckbutton")
        self.start_from_scrub_chk.grid(row=13, column=0, columnspan=2, sticky="w", pady=(6,0))

        # Keyframes Save/Load in Convert section
        kf_actions = ttk.Frame(action_frame, style="Custom.TFrame")
        kf_actions.grid(row=14, column=0, columnspan=2, sticky="w", pady=(6,0))
        ttk.Button(kf_actions, text="Save Keyframes", command=self.save_keyframes, style="Custom.TButton").pack(side="left")
        ttk.Button(kf_actions, text="Load Keyframes", command=self.load_keyframes, style="Custom.TButton").pack(side="left", padx=(6,0))

        # Right panel: preview and logs
        right = ttk.Frame(self.main_paned, padding=(10,10), style="Custom.TFrame")
        self.right_container = right
        self.main_paned.add(right, weight=3)

        def _enforce_left_min(event=None):
            try:
                panes = self.main_paned.panes()
                if len(panes) < 2:
                    return
                min_width = getattr(self, "left_panel_min_width", 0) or 0
                if min_width <= 0:
                    return
                current = self.main_paned.sashpos(0)
                if current < min_width:
                    self.main_paned.sashpos(0, min_width)
            except Exception:
                pass

        for seq in ("<Configure>", "<ButtonRelease-1>", "<B1-Motion>"):
            self.main_paned.bind(seq, _enforce_left_min)
        self.root.after(0, _enforce_left_min)
        # Compact system info at top of right
        self.sysinfo_label = ttk.Label(right, text="System: -", anchor="w", style="Custom.TLabel")
        self.sysinfo_label.pack(side="top", fill="x", pady=(0,6))
        # Show/Hide system info
        sysinfo_toggle = ttk.Frame(right, style="Custom.TFrame")
        sysinfo_toggle.pack(fill="x", pady=(0,4))
        self.show_sysinfo = tk.BooleanVar(value=True)
        sysinfo_chk = ttk.Checkbutton(sysinfo_toggle, text="Show system info", variable=self.show_sysinfo, command=self.on_toggle_sysinfo, style="Custom.TCheckbutton")
        sysinfo_chk.pack(side="left")
        _, preview_frame = self._create_section(
            right,
            "Preview",
            container_pack={"fill": "both", "expand": True, "pady": (0, 0)},
            body_pack={"fill": "both", "expand": True},
        )

        # Canvas for preview
        self.canvas = tk.Canvas(preview_frame, bg="#222", width=640, height=360, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind('<Configure>', self._on_preview_canvas_resize)
        self._show_preview_placeholder()

        # Transport controls under preview
        transport = ttk.Frame(preview_frame, style="Custom.TFrame")
        transport.pack(fill="x", pady=(6,0))
        ttk.Button(transport, text="Start", command=lambda: self.nudge_scrub('home'), style="Custom.TButton").pack(side="left")
        ttk.Button(transport, text="Back 10%", command=lambda: self.jump_by_percent(-0.10), style="Custom.TButton").pack(side="left", padx=(6,0))
        self.play_pause_btn = ttk.Button(transport, text="Play", command=self.toggle_preview, style="Custom.TButton")
        self.play_pause_btn.pack(side="left", padx=(6,0))
        ttk.Button(transport, text="Skip 10%", command=lambda: self.jump_by_percent(0.10), style="Custom.TButton").pack(side="left", padx=(6,0))
        ttk.Button(transport, text="End", command=lambda: self.nudge_scrub('end'), style="Custom.TButton").pack(side="left", padx=(6,0))

        # Snapshot and FPS controls
        pv_ctrl = ttk.Frame(preview_frame, style="Custom.TFrame")
        pv_ctrl.pack(fill="x", pady=(4,0))
        self.snapshot_btn = ttk.Button(pv_ctrl, text="Save Snapshot", command=self.save_snapshot, style="Custom.TButton")
        self.snapshot_btn.pack(side="left")
        fps_box = ttk.Frame(pv_ctrl, style="Custom.TFrame")
        fps_box.pack(side="right", fill="x", expand=True)
        fps_header = ttk.Frame(fps_box, style="Custom.TFrame")
        fps_header.pack(fill="x")
        fps_row = ttk.Frame(fps_header, style="Custom.TFrame")
        fps_row.pack(side="right")
        self.preview_fps_label = ttk.Label(fps_row, text=f"Preview FPS: {int(self.preview_fps_value)}", style="Custom.TLabel")
        self.preview_fps_label.pack(side="left", padx=(0,6))
        self.actual_fps_label = ttk.Label(fps_row, text="Actual FPS: --", style="Custom.TLabel")
        self.actual_fps_label.pack(side="left")
        self.preview_fps_scale = tk.Scale(
            fps_box,
            from_=4,
            to=60,
            orient="horizontal",
            resolution=1,
            variable=self.preview_fps,
            length=160,
            command=lambda _=None: self._on_preview_fps_change()
        )
        self.preview_fps_scale.pack(anchor="e", pady=(4,0))

        scale_frame = ttk.Frame(preview_frame, style="Custom.TFrame")
        scale_frame.pack(fill="x", pady=(4,0))
        scale_header = ttk.Frame(scale_frame, style="Custom.TFrame")
        scale_header.pack(fill="x")
        scale_row = ttk.Frame(scale_header, style="Custom.TFrame")
        scale_row.pack(side="right")
        ttk.Label(scale_row, text="Preview scale:", style="Custom.TLabel").pack(side="left")
        self.preview_scale_label = ttk.Label(scale_row, text=f"{int(self.preview_scale.get())}%", style="Custom.TLabel")
        self.preview_scale_label.pack(side="left", padx=(4,0))
        self.preview_scale_slider = tk.Scale(
            scale_frame,
            from_=25,
            to=100,
            orient="horizontal",
            resolution=5,
            showvalue=False,
            length=160,
            variable=self.preview_scale,
            command=lambda _=None: self._on_preview_scale_change()
        )
        self.preview_scale_slider.pack(anchor="e", pady=(4,0))

        # Scrub bar under preview
        scrub_frame = ttk.Frame(preview_frame, style="Custom.TFrame")
        scrub_frame.pack(fill="x", pady=(6,0))
        self.scrub_var = tk.IntVar(value=0)
        self.scrub_scale = tk.Scale(scrub_frame, from_=0, to=100, orient="horizontal", resolution=1, variable=self.scrub_var, length=600, command=lambda v: self.on_scrub(int(float(v))))
        self.scrub_scale.pack(side="left", fill="x", expand=True)
        # Percent label on top (right)
        pct_frame = ttk.Frame(preview_frame, style="Custom.TFrame")
        pct_frame.pack(fill="x", pady=(0,0))
        self.scrub_pct_label = ttk.Label(pct_frame, text="0%", style="Custom.TLabel")
        self.scrub_pct_label.pack(side="right")

        # Keyframe HUD timeline (ticks)
        self.kf_canvas = tk.Canvas(preview_frame, height=6, bg="#333", highlightthickness=0)
        self.kf_canvas.pack(fill="x", pady=(2,0))
        try:
            self.kf_canvas.bind('<Configure>', lambda e: self.draw_kf_ticks())
        except Exception:
            pass
        # Keep scrub bar length in sync with preview canvas width
        # Keyframe controls under preview
        kf_frame = ttk.Frame(preview_frame, style="Custom.TFrame")
        kf_frame.pack(fill="x", pady=(4,0))
        self.kf_add_btn = ttk.Button(kf_frame, text="Add Keyframe", command=self.add_keyframe_at_current, style="Custom.TButton")
        self.kf_add_btn.pack(side="left")
        self.kf_del_btn = ttk.Button(kf_frame, text="Delete Keyframe", command=self.delete_keyframe_at_current, style="Custom.TButton")
        self.kf_del_btn.pack(side="left", padx=(6,0))
        self.kf_copy_btn = ttk.Button(kf_frame, text="Copy", command=self.copy_keyframe, style="Custom.TButton")
        self.kf_copy_btn.pack(side="left", padx=(6,0))
        self.kf_cut_btn = ttk.Button(kf_frame, text="Cut", command=self.cut_keyframe, style="Custom.TButton")
        self.kf_cut_btn.pack(side="left", padx=(6,0))
        self.kf_paste_btn = ttk.Button(kf_frame, text="Paste", command=self.paste_keyframe, style="Custom.TButton")
        self.kf_paste_btn.pack(side="left", padx=(6,0))
        # initial state
        try:
            self.kf_del_btn.configure(state="disabled")
            self.kf_copy_btn.configure(state="disabled")
            self.kf_cut_btn.configure(state="disabled")
            self.kf_paste_btn.configure(state="disabled")
        except Exception:
            pass

        # Status line below timeline
        self.status_label = ttk.Label(
            preview_frame,
            textvariable=self.last_action_text,
            style="Custom.TLabel",
            anchor="w"
        )
        self.status_label.pack(fill="x", pady=(4,0))
        _status_configure_orig = self.status_label.configure

        def _status_configure_proxy(*args, **kwargs):
            result = _status_configure_orig(*args, **kwargs)
            text = None
            if "text" in kwargs:
                text = kwargs["text"]
            elif len(args) >= 2 and args[0] == "text":
                text = args[1]
            if text:
                self._record_action(text)
            return result

        self.status_label.configure = _status_configure_proxy
        self.status_label.config = _status_configure_proxy
        self._record_action("Ready")

        # Make sure combobox dropdown matches theme where possible
        try:
            self.style.configure('Custom.TCombobox', fieldbackground=self.day_entry_bg, background=self.day_entry_bg)
        except Exception:
            pass
        try:
            self._on_audio_volume_change()
        except Exception:
            pass
        try:
            self._on_mux_audio_toggled()
        except Exception:
            pass
        try:
            self._on_music_volume_change()
        except Exception:
            pass
        try:
            self._on_music_offset_change()
        except Exception:
            pass
        try:
            self._on_preview_scale_change()
        except Exception:
            pass
        try:
            self._on_roi_overlay_change()
        except Exception:
            pass
        try:
            self._update_kf_buttons(int(self.scrub_var.get() or 0))
        except Exception:
            pass
        self._update_clipboard_buttons()
        try:
            self._update_polyline_listbox()
        except Exception:
            pass
        try:
            self._update_music_label()
        except Exception:
            pass

        try:
            self.refresh_recent_projects()
        except Exception:
            pass

        try:
            self._restore_autosave_if_available()
        except Exception:
            pass

    def _hotkeys_blocked(self):
        try:
            widget = self.root.focus_get()
        except Exception:
            widget = None
        if widget is None:
            return False
        try:
            import tkinter.ttk as ttk_mod  # local alias to avoid circular references
        except Exception:
            ttk_mod = ttk
        blocking_widgets = (tk.Entry, tk.Text)
        try:
            blocking_widgets = blocking_widgets + (ttk_mod.Entry, ttk_mod.Combobox)
        except Exception:
            pass
        try:
            if isinstance(widget, blocking_widgets):
                return True
        except Exception:
            pass
        try:
            cls_name = widget.winfo_class()
            if cls_name in {"Entry", "TEntry", "Text", "Spinbox", "TCombobox"}:
                return True
        except Exception:
            pass
        return False

    def _bind_hotkey(self, sequence, func, ignore_focus=False):
        def handler(event=None):
            if not ignore_focus and self._hotkeys_blocked():
                return
            try:
                return func()
            except TypeError:
                if event is not None:
                    return func(event)
                return func()
        self.root.bind(sequence, handler)

    def run(self):
        # periodic UI queue + preview_queue consumer
        self._periodic_check()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        # Hotkeys
        bind = self._bind_hotkey
        bind('<p>', self.toggle_preview)
        bind('<P>', self.toggle_preview)
        bind('<c>', self.start_conversion_thread)
        bind('<C>', self.start_conversion_thread)
        bind('<d>', self.show_diagnostics)
        bind('<D>', self.show_diagnostics)
        bind('<t>', self._cycle_theme)
        bind('<T>', self._cycle_theme)
        bind('<m>', self.toggle_mirror)
        bind('<M>', self.toggle_mirror)
        bind('<Control-n>', self.new_project, ignore_focus=True)
        bind('<Control-N>', self.new_project, ignore_focus=True)
        bind('<Control-Shift-C>', self.clear_project, ignore_focus=True)
        bind('<Control-s>', self.save_project, ignore_focus=True)
        bind('<Control-S>', self.save_project, ignore_focus=True)
        bind('<Control-o>', self.load_project, ignore_focus=True)
        bind('<Control-O>', self.load_project, ignore_focus=True)
        bind('<Control-e>', self.start_conversion_thread, ignore_focus=True)
        bind('<Control-E>', self.start_conversion_thread, ignore_focus=True)
        bind('<Control-Shift-F>', self.detect_faces_roi, ignore_focus=True)
        bind('<Control-Shift-P>', self.detect_person_roi, ignore_focus=True)
        bind('<Control-m>', self.load_music_track, ignore_focus=True)
        bind('<f>', self.toggle_flip)
        bind('<F>', self.toggle_flip)
        bind('<o>', self.open_last_output)
        bind('<O>', self.open_last_output)
        bind('<space>', self.toggle_preview)
        bind('<Left>', lambda: self.nudge_scrub(-1))
        bind('<Right>', lambda: self.nudge_scrub(1))
        bind('<Shift-Left>', lambda: self.nudge_scrub(-10))
        bind('<Shift-Right>', lambda: self.nudge_scrub(10))
        bind('<Home>', lambda: self.nudge_scrub('home'))
        bind('<End>', lambda: self.nudge_scrub('end'))
        bind('<r>', self.toggle_rotate)
        bind('<R>', self.toggle_rotate)
        bind('<i>', self.on_toggle_sysinfo)
        bind('<I>', self.on_toggle_sysinfo)
        # keyframe hotkeys
        bind('<k>', self.add_keyframe_at_current)
        bind('<K>', self.delete_keyframe_at_current)
        # quick actions
        bind('<Control-Shift-R>', self.extra_reset_params, ignore_focus=True)
        bind('<Control-Shift-S>', self.save_snapshot, ignore_focus=True)
        bind('<g>', self.save_snapshot)
        bind('<b>', self.start_batch_thread)
        bind('<s>', self.save_params_preset)
        bind('<l>', self.load_params_preset)
        section_hotkeys = [
            ('<Control-Alt-1>', 'source_video'),
            ('<Control-Alt-2>', 'project'),
            ('<Control-Alt-3>', 'overlays_face'),
            ('<Control-Alt-4>', 'style_templates_style_transfer'),
            ('<Control-Alt-5>', 'region_of_interest_roi'),
            ('<Control-Alt-6>', 'batch_queue'),
            ('<Control-Alt-7>', 'style_filter'),
            ('<Control-Alt-8>', 'parameters'),
            ('<Control-Alt-9>', 'audio'),
            ('<Control-Alt-0>', 'convert'),
            ('<Control-Alt-P>', 'preview'),
        ]
        for seq, sid in section_hotkeys:
            bind(seq, lambda s=sid: self.toggle_section(s), ignore_focus=True)
        self.root.mainloop()

    def _record_action(self, text):
        try:
            if text is None:
                return
            text = str(text)
            if not text.strip():
                return
            self.last_action_text.set(text)
        except Exception:
            pass

    def _apply_active_frame_state(self, payload):
        if not isinstance(payload, dict):
            return
        if not getattr(self, "stop_preview", False):
            return
        style_name = payload.get('active_style')
        if style_name and style_name in AVAILABLE_STYLES:
            try:
                if self.selected_style.get() != style_name:
                    self.selected_style.set(style_name)
                    self.on_style_change()
            except Exception:
                pass
        params_map = payload.get('active_params')
        if isinstance(params_map, dict):
            for key, value in params_map.items():
                var = self.param_vars.get(key)
                if var is None:
                    continue
                try:
                    if isinstance(var, tk.IntVar):
                        var.set(int(round(value)))
                    else:
                        var.set(float(value))
                except Exception:
                    pass
        roi_state = payload.get('active_roi')
        if isinstance(roi_state, dict):
            try:
                self._apply_roi_settings(roi_state)
                self.roi_poly_shapes = list(roi_state.get('polylines') or [])
                self._update_polyline_listbox()
            except Exception:
                pass
        frame_idx = payload.get('active_frame')
        if frame_idx is not None:
            try:
                idx = int(frame_idx)
                self.scrub_var.set(idx)
                self._update_scrub_percent(idx)
                self._update_kf_buttons(idx)
            except Exception:
                pass

    def _on_export_basename_blur(self, event=None):
        try:
            current = (self.export_basename.get() or "").strip()
            self.export_basename.set(current)
        except Exception:
            pass
        self._mark_dirty()

    def _on_export_basename_commit(self, event=None):
        self._on_export_basename_blur(event)
        try:
            self.root.focus_set()
        except Exception:
            pass
        self._mark_dirty()
        return "break"

    def _mark_dirty(self):
        try:
            self.project_dirty = True
        except Exception:
            self.project_dirty = True
        try:
            if self._autosave_after_id:
                self.root.after_cancel(self._autosave_after_id)
        except Exception:
            pass
        try:
            self._autosave_after_id = self.root.after(self.autosave_interval_ms, self._autosave_project)
        except Exception:
            pass

    def _show_preview_placeholder(self, width=None, height=None):
        try:
            canvas = getattr(self, "canvas", None)
            if canvas is None:
                return
            w = int(width if width else (canvas.winfo_width() or 640))
            h = int(height if height else (canvas.winfo_height() or 360))
            w = max(64, w)
            h = max(64, h)
            from PIL import Image, ImageDraw
            img = Image.new("RGB", (w, h), "#222222")
            draw = ImageDraw.Draw(img)
            text = "Load a video to preview"
            tw, th = draw.textsize(text)
            draw.text(((w - tw) // 2, (h - th) // 2), text, fill="#787878")
            self.preview_placeholder_tk = ImageTk.PhotoImage(img)
            self.preview_image_tk = self.preview_placeholder_tk
            if self.preview_image_id is None:
                self.preview_image_id = canvas.create_image(w // 2, h // 2, image=self.preview_image_tk, anchor="center")
            else:
                canvas.itemconfig(self.preview_image_id, image=self.preview_image_tk)
                canvas.coords(self.preview_image_id, w // 2, h // 2)
            self.last_preview_pil = None
        except Exception:
            pass

    def _on_preview_canvas_resize(self, event):
        try:
            width = max(120, int(getattr(event, "width", 640)))
        except Exception:
            width = 640
        try:
            if hasattr(self, "scrub_scale"):
                self.scrub_scale.configure(length=width)
        except Exception:
            pass
        try:
            if hasattr(self, "kf_canvas"):
                self.kf_canvas.configure(width=width)
        except Exception:
            pass
        try:
            height = int(getattr(event, "height", 0))
        except Exception:
            height = None
        try:
            if not self.video_path and self.last_preview_pil is None:
                self._show_preview_placeholder(width=width, height=height)
        except Exception:
            pass

    def _refresh_preview_frame(self, idx):
        try:
            if self.stop_preview:
                self.scrub_request = idx
            elif self.video_path:
                self._show_frame_at(idx)
        except Exception:
            pass

    def _update_clipboard_buttons(self):
        try:
            state = "normal" if self.keyframe_clipboard else "disabled"
            if hasattr(self, "kf_paste_btn"):
                self.kf_paste_btn.configure(state=state)
        except Exception:
            pass

    def _read_frame_at(self, idx):
        if not self.video_path:
            return None
        try:
            import cv2
            cap = cv2.VideoCapture(self.video_path)
            try:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            except Exception:
                pass
            ret, frame = cap.read()
            try:
                cap.release()
            except Exception:
                pass
            if not ret:
                return None
            try:
                if self.mirror_enabled.get() and self.flip_enabled.get():
                    frame = cv2.flip(frame, -1)
                elif self.mirror_enabled.get():
                    frame = cv2.flip(frame, 1)
                elif self.flip_enabled.get():
                    frame = cv2.flip(frame, 0)
                if bool(self.rotate_enabled.get()):
                    frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
            except Exception:
                pass
            return frame
        except Exception:
            return None

    def _periodic_sysinfo(self):
        try:
            if bool(self.show_sysinfo.get()):
                self.update_system_info()
        except Exception:
            pass
        # refresh every 2 seconds
        try:
            self.root.after(2000, self._periodic_sysinfo)
        except Exception:
            pass

    def _show_frame_at(self, idx:int):
        try:
            self._current_preview_frame_index = idx
            frame = self._read_frame_at(idx)
            if frame is None:
                return
            # params + keyframes
            params = self.get_params_for_frame(idx)
            try:
                preview_frame = self.engine.process_frame(frame, self.selected_style.get(), self.overlays, self.templates, params=params, preview=True)
            except Exception:
                preview_frame = frame
            # ROI
            try:
                roi_data = self.get_roi_for_frame(idx)
                mask = self._get_roi_mask_for_frame(preview_frame, roi_override=roi_data, frame_index=idx)
                if mask is not None:
                    import numpy as _np
                    m3 = _np.dstack([mask, mask, mask])
                    preview_frame = (preview_frame.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                    preview_info = (roi_data or {}).get('preview') if roi_data else None
                    overlay_enabled = bool((preview_info or {}).get('enabled', bool(self.roi_preview_enabled.get())))
                    overlay_opacity = float((preview_info or {}).get('opacity', self.roi_preview_opacity.get()))
                    if overlay_enabled and overlay_opacity > 0.0:
                        preview_frame = self._apply_roi_overlay(preview_frame, mask, overlay_opacity)
            except Exception:
                pass
            # enqueue to preview queue
            try:
                from PIL import Image
                pil_img = Image.fromarray(preview_frame[..., ::-1])
                if not self.preview_queue.full():
                    self.preview_queue.put_nowait(pil_img)
                else:
                    try:
                        _ = self.preview_queue.get_nowait()
                        self.preview_queue.put_nowait(pil_img)
                    except Exception:
                        pass
            except Exception:
                pass
        except Exception:
            pass

    def _periodic_check(self):
        """
        Handles both UI updates (progress/ETA/status) and draining the preview queue.
        The preview queue is consumed on the main thread so all Tk calls happen safely.
        """
        try:
            while True:
                item = self.ui_queue.get_nowait()
                if isinstance(item, dict):
                    if item.get("cutout_export_done"):
                        self._cutout_export_busy = False
                        self.convert_btn.configure(state="normal")
                        self.stop_btn.configure(state="disabled")
                        self.output_path = item.get("output")
                        self.open_file_btn.configure(state="normal" if self.output_path else "disabled")
                    if _PROGRESS in item:
                        val = item[_PROGRESS]
                        try:
                            self.progress_var.set(val)
                            self.progress_label.configure(text=f"{int(val)}%")
                        except Exception:
                            pass
                    if _ETA in item:
                        try:
                            self.eta_label.configure(text=f"ETA: {item[_ETA]}")
                        except Exception:
                            pass
                    if _STATUS in item:
                        try:
                            self.status_label.configure(text=item[_STATUS])
                        except Exception:
                            pass
                    if 'bench' in item:
                        try:
                            b = item['bench']
                            self.bench_label.configure(text=f"Bench: {b.get('ms','--')} ms | avg {b.get('avg','--')} ms | {b.get('fps','--')} FPS")
                            if b.get('fps'):
                                self.actual_fps_label.configure(text=f"Actual FPS: {b.get('fps')}")
                        except Exception:
                            pass
                    if 'scrub' in item:
                        try:
                            val = int(item['scrub'])
                            self.scrub_var.set(val)
                            self._update_scrub_percent(val)
                            self._update_kf_buttons(val)
                        except Exception:
                            pass
                    if 'active_frame' in item:
                        try:
                            self._apply_active_frame_state(item)
                        except Exception:
                            pass
                    if 'bench' in item:
                        try:
                            b = item['bench']
                            self.bench_label.configure(text=f"Bench: {b.get('ms','--')} ms | avg {b.get('avg','--')} ms | {b.get('fps','--')} FPS")
                        except Exception:
                            pass
                self.ui_queue.task_done()
        except queue.Empty:
            pass

        # --- Preview queue consumer (main thread) ---
        try:
            pil_img = self.preview_queue.get_nowait()   # PIL.Image.Image
            # ensure canvas geometry is updated
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            cw = max(1, self.canvas.winfo_width() or 640)
            ch = max(1, self.canvas.winfo_height() or 360)

            # preserve aspect ratio and fit into canvas
            img_w, img_h = pil_img.size
            scale_factor = getattr(self, '_preview_scale_factor', 1.0)
            if scale_factor < 0.999:
                scaled_w = max(1, int(img_w * scale_factor))
                scaled_h = max(1, int(img_h * scale_factor))
                pil_img = pil_img.resize((scaled_w, scaled_h), Image.LANCZOS)
                img_w, img_h = pil_img.size
            scale = min(cw / img_w, ch / img_h)
            new_w = max(1, int(img_w * scale))
            new_h = max(1, int(img_h * scale))
            display = pil_img.resize((new_w, new_h), Image.LANCZOS)
            try:
                self.last_preview_pil = display.copy()
            except Exception:
                self.last_preview_pil = None

            # create/update PhotoImage on main thread (avoid creating in worker thread)
            try:
                self.preview_image_tk = ImageTk.PhotoImage(display)
                if self.preview_image_id is None:
                    # place centered
                    self.preview_image_id = self.canvas.create_image(cw//2, ch//2, image=self.preview_image_tk, anchor="center")
                else:
                    self.canvas.itemconfig(self.preview_image_id, image=self.preview_image_tk)
                    # reposition in case canvas was resized
                    self.canvas.coords(self.preview_image_id, cw//2, ch//2)
            except Exception as e:
                # if creating PhotoImage fails, ignore and continue
                print("Preview update error (PhotoImage):", e)

            self.preview_queue.task_done()
        except queue.Empty:
            pass

        # schedule next periodic check (main thread)
        self.root.after(16, self._periodic_check)  # ~60 Hz UI poll

    def load_video(self):
        initdir = self.last_video_dir if self.last_video_dir and os.path.isdir(self.last_video_dir) else None
        path = filedialog.askopenfilename(title="Select video file",
                                          initialdir=initdir,
                                          filetypes=[("Video files","*.mp4;*.avi;*.mov;*.mkv"),("All files","*.*")])
        if path:
            self._load_video_path(path)
        else:
            self.status_label.configure(text="Video load cancelled.")

    def refresh_recent(self):
        try:
            self.recent_files = load_recent()
            self.recent_combo.configure(values=self.recent_files)
        except Exception:
            pass

    def refresh_recent_overlays(self):
        try:
            self.recent_overlays = load_recent_kind("overlays")
            self.recent_overlay_combo.configure(values=self.recent_overlays)
        except Exception:
            pass

    def refresh_recent_templates(self):
        try:
            self.recent_templates = load_recent_kind("templates")
            self.recent_template_combo.configure(values=self.recent_templates)
        except Exception:
            pass

    def load_video_from_recent(self):
        path = self.recent_var.get()
        if not path:
            return
        if not os.path.exists(path):
            messagebox.showwarning("Missing file", "This recent file no longer exists.")
            # refresh to drop stale entries on next save
            self.refresh_recent()
            return
        self._load_video_path(path)

    def _load_video_path(self, path):
        if getattr(self, "_cutout_export_busy", False):
            messagebox.showinfo("Export running", "Stop or finish the current export before replacing the source.")
            return
        if getattr(self, 'cutout_session', None):
            self.cutout_session.close()
            self.cutout_session = None
            if self.roi_mode.get() == 'SmartCutout':
                self.roi_mode.set('None')
        try:
            self.video_path = path
            try:
                current_base = (self.export_basename.get() or "").strip()
            except Exception:
                current_base = ""
            if not current_base:
                try:
                    self.export_basename.set(os.path.splitext(os.path.basename(path))[0])
                except Exception:
                    pass
            self.vid_label.configure(text=os.path.basename(path))
            self.status_label.configure(text="Video loaded.")
            self.last_video_dir = os.path.dirname(path)
            self.settings["last_video_dir"] = self.last_video_dir
            save_settings(self.settings)
            add_recent(path)
            self.refresh_recent()
            # set scrub range and percent from video properties
            try:
                props = read_video_properties(path)
                total = int(props.get('frame_count', 0) or 0)
                if total > 0:
                    self.total_frames = total
                    self.scrub_scale.configure(to=total-1)
                    self.scrub_var.set(0)
                    self._update_scrub_percent(0)
                    try:
                        self.draw_kf_ticks()
                    except Exception:
                        pass
                else:
                    self.total_frames = 0
                    self.scrub_scale.configure(to=100)
                    self.scrub_var.set(0)
                    self._update_scrub_percent(0)
            except Exception:
                pass
            # update system info line
            try:
                self.update_system_info()
            except Exception:
                pass
            try:
                self._refresh_preview_frame(int(self.scrub_var.get() or 0))
            except Exception:
                pass
        except Exception:
            pass

    def add_overlay_from_recent(self):
        path = self.recent_overlay_var.get()
        if not path or not os.path.exists(path):
            self.refresh_recent_overlays()
            return
        if path not in self.overlays:
            self.overlays.append(path)
            self.overlay_listbox.insert("end", os.path.basename(path))
        self.status_label.configure(text=f"Overlay added: {os.path.basename(path)}")

    def add_template_from_recent(self):
        path = self.recent_template_var.get()
        if not path or not os.path.exists(path):
            self.refresh_recent_templates()
            return
        if path not in self.templates:
            self.templates.append(path)
            self.template_listbox.insert("end", os.path.basename(path))
        self.status_label.configure(text=f"Template added: {os.path.basename(path)}")

    def load_overlays(self):
        initdir = self.last_overlay_dir if self.last_overlay_dir and os.path.isdir(self.last_overlay_dir) else None
        paths = filedialog.askopenfilenames(title="Select overlay PNG(s)",
                                            initialdir=initdir,
                                            filetypes=[("PNG images","*.png")])
        if paths:
            for p in paths:
                if p not in self.overlays:
                    self.overlays.append(p)
                    self.overlay_listbox.insert("end", os.path.basename(p))
            self.status_label.configure(text=f"{len(self.overlays)} overlay(s) loaded.")
            try:
                self.last_overlay_dir = os.path.dirname(paths[0])
                self.settings["last_overlay_dir"] = self.last_overlay_dir
                save_settings(self.settings)
                for p in paths:
                    add_recent_kind("overlays", p)
                self.refresh_recent_overlays()
            except Exception:
                pass
        else:
            self.status_label.configure(text="Overlay load cancelled.")

    def remove_selected_overlay(self):
        sel = self.overlay_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        self.overlay_listbox.delete(idx)
        del self.overlays[idx]
        self.status_label.configure(text=f"{len(self.overlays)} overlay(s) remaining.")

    def load_templates(self):
        initdir = self.last_template_dir if self.last_template_dir and os.path.isdir(self.last_template_dir) else None
        paths = filedialog.askopenfilenames(title="Select style template(s)",
                                            initialdir=initdir,
                                            filetypes=[("Image files","*.jpg;*.jpeg;*.png"),("All files","*.*")])
        if paths:
            for p in paths:
                if p not in self.templates:
                    self.templates.append(p)
                    self.template_listbox.insert("end", os.path.basename(p))
            self.status_label.configure(text=f"{len(self.templates)} template(s) loaded.")
            try:
                self.last_template_dir = os.path.dirname(paths[0])
                self.settings["last_template_dir"] = self.last_template_dir
                save_settings(self.settings)
                for p in paths:
                    add_recent_kind("templates", p)
                self.refresh_recent_templates()
            except Exception:
                pass
        else:
            self.status_label.configure(text="Template load cancelled.")

    def remove_selected_template(self):
        sel = self.template_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        self.template_listbox.delete(idx)
        del self.templates[idx]
        self.status_label.configure(text=f"{len(self.templates)} template(s) remaining.")

    def on_style_change(self):
        style = self.selected_style.get()
        hint = []
        if face_overlay_requires_overlay(style):
            hint.append("Face Overlay selected: please add at least one PNG overlay.")
        if style_transfer_requires_template(style):
            hint.append("Style Transfer selected: please add at least one template image (JPG/PNG).")
        if not hint:
            hint = ["Tip: pick a style and add assets if required."]
        self.style_hint.configure(text=" ".join(hint))
        # rebuild parameter controls for the selected style
        self.build_params_controls(style)

    def refresh_style_list(self):
        try:
            styles = get_styles_for_engine(self.engine_name.get())
        except Exception:
            styles = AVAILABLE_STYLES
        try:
            self.style_combo.configure(values=styles)
        except Exception:
            pass
        # enforce current selection is valid
        try:
            cur = self.selected_style.get()
            if cur not in styles:
                self.selected_style.set(styles[0] if styles else "Original")
        except Exception:
            pass

    def build_params_controls(self, style_name):
        # clear old widgets
        for w in self.current_param_widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self.current_param_widgets = []
        self.param_vars = {}
        # keyframes structure: [ {"frame": int, "params": {...}, "roi": {...}} ]
        if not hasattr(self, 'keyframes'):
            self.keyframes = []

        params_def = STYLE_PARAMS.get(style_name, [])
        if not params_def:
            lbl = ttk.Label(self.params_container, text="No parameters for this style.", style="Custom.TLabel")
            lbl.pack(anchor="w")
            self.current_param_widgets.append(lbl)
            # ensure theme applied to newly created label
            self.apply_theme()
            return

        for p in params_def:
            key = p["key"]
            label = p.get("label", key)
            ptype = p.get("type", "float")
            mn = p.get("min", 0)
            mx = p.get("max", 1)
            step = p.get("step", 0.01)
            default = p.get("default", mn)
            # create label
            lbl = ttk.Label(self.params_container, text=label, style="Custom.TLabel")
            lbl.pack(anchor="w", pady=(4,0))
            self.current_param_widgets.append(lbl)
            # choose variable type
            if ptype == "int":
                var = tk.IntVar(value=int(default))
                scale = tk.Scale(self.params_container, from_=mn, to=mx, orient="horizontal", resolution=step, variable=var, length=220)
            else:
                var = tk.DoubleVar(value=float(default))
                scale = tk.Scale(self.params_container, from_=mn, to=mx, orient="horizontal", resolution=step, variable=var, length=220)
            scale.pack(anchor="w", fill="x")
            try:
                scale.bind('<ButtonPress-1>', lambda e, _k=key: self.on_param_drag_start(_k))
                scale.bind('<B1-Motion>', lambda e, _k=key: self.on_param_drag(_k))
                scale.bind('<ButtonRelease-1>', lambda e, _k=key: self.on_param_drag_end(_k))
            except Exception:
                pass
            self.current_param_widgets.append(scale)
            self.param_vars[key] = var

        # Apply theme to newly created widgets (scales/labels)
        self.apply_theme()

    def collect_params(self):
        # Collect current param values to pass into filters
        result = {}
        for k, v in self.param_vars.items():
            try:
                # IntVar vs DoubleVar differentiation handled by type check
                if isinstance(v, tk.IntVar):
                    result[k] = int(v.get())
                else:
                    result[k] = float(v.get())
            except Exception:
                # fallback: skip param
                pass
        return result

    # --------- Keyframes ---------
    def _neighbor_keys(self, frame_idx):
        try:
            if not self.keyframes:
                return None, None
            lst = sorted(self.keyframes, key=lambda x: int(x.get('frame',0)))
            f = int(frame_idx)
            exact = [it for it in lst if int(it.get('frame',0)) == f]
            if exact:
                return exact[0], exact[0]
            prev = None; nxt = None
            for it in lst:
                fr = int(it.get('frame',0))
                if fr < f:
                    prev = it
                elif fr > f:
                    nxt = it
                    break
            return prev, nxt
        except Exception:
            return None, None

    def _ease_factor(self, value, mode):
        try:
            import math
            m = (mode or 'linear').lower()
            if m == 'ease-in':
                return value * value
            if m == 'ease-out':
                return 1.0 - (1.0 - value) * (1.0 - value)
            if m == 'ease-in-out':
                return 0.5 * (1 - math.cos(math.pi * value))
        except Exception:
            pass
        return value

    def _copy_roi_dict(self, roi):
        if roi is None:
            return None
        try:
            import copy
            return copy.deepcopy(roi)
        except Exception:
            return roi

    def _interp_roi_dict(self, roi0, roi1, f0, f1, f, ease):
        import math
        roi0 = self._copy_roi_dict(roi0)
        roi1 = self._copy_roi_dict(roi1)
        if roi0 is None and roi1 is None:
            return None
        if roi0 is None:
            return self._copy_roi_dict(roi1)
        if roi1 is None or f1 == f0:
            return self._copy_roi_dict(roi0)
        t = (f - f0) / float(f1 - f0)
        t = self._ease_factor(max(0.0, min(1.0, t)), ease)
        res = self._copy_roi_dict(roi0)
        res['mode'] = roi1.get('mode', roi0.get('mode', 'None')) if roi1 else roi0.get('mode', 'None')
        # interpolate feather
        try:
            f0v = int(roi0.get('feather', 0) or 0)
        except Exception:
            f0v = 0
        try:
            f1v = int((roi1 or {}).get('feather', 0) or 0)
        except Exception:
            f1v = f0v
        res['feather'] = int(round(f0v * (1.0 - t) + f1v * t))
        # interpolate rect
        rect0 = (roi0 or {}).get('rect')
        rect1 = (roi1 or {}).get('rect') if roi1 else None
        if rect0 and rect1:
            res['rect'] = {
                'x': int(round(int(rect0.get('x', 0)) * (1.0 - t) + int(rect1.get('x', 0)) * t)),
                'y': int(round(int(rect0.get('y', 0)) * (1.0 - t) + int(rect1.get('y', 0)) * t)),
                'w': int(round(int(rect0.get('w', 0)) * (1.0 - t) + int(rect1.get('w', 0)) * t)),
                'h': int(round(int(rect0.get('h', 0)) * (1.0 - t) + int(rect1.get('h', 0)) * t)),
            }
        elif rect1:
            res['rect'] = self._copy_roi_dict(rect1)
        # interpolate polylines when possible
        polys0 = (roi0 or {}).get('polylines') or []
        polys1 = (roi1 or {}).get('polylines') or []
        if polys0 and polys1 and len(polys0) == len(polys1):
            new_polys = []
            for sh0, sh1 in zip(polys0, polys1):
                pts0 = sh0.get('points') or []
                pts1 = sh1.get('points') or []
                if len(pts0) == len(pts1) and pts0:
                    interp_pts = []
                    for (x0, y0), (x1, y1) in zip(pts0, pts1):
                        nx = int(round(x0 * (1.0 - t) + x1 * t))
                        ny = int(round(y0 * (1.0 - t) + y1 * t))
                        interp_pts.append((nx, ny))
                    f0p = int(sh0.get('feather', 0) or 0)
                    f1p = int(sh1.get('feather', 0) or 0)
                    new_polys.append({'points': interp_pts, 'feather': int(round(f0p * (1.0 - t) + f1p * t))})
                else:
                    new_polys.append(self._copy_roi_dict(sh0))
            res['polylines'] = new_polys
        elif polys0 or polys1:
            res['polylines'] = self._copy_roi_dict(polys1 if polys1 else polys0)
        # propagate simple keys
        for key in ("mask_path", "mask_video_path", "colorkey", "preview", "auto"):
            if roi1 and key in roi1:
                res[key] = self._copy_roi_dict(roi1.get(key))
            elif roi0 and key in roi0 and key not in res:
                res[key] = self._copy_roi_dict(roi0.get(key))
        return res

    def _interp_params(self, p0, p1, f0, f1, f):
        try:
            res = dict(p0)
            if p1 is None or f1 == f0:
                return res
            a = (f - f0) / float(f1 - f0)
            mode = None
            try:
                for it in (self.keyframes or []):
                    if int(it.get('frame', -1)) == f0 and it.get('ease'):
                        mode = it.get('ease')
                        break
            except Exception:
                mode = None
            if mode is None and hasattr(self, 'kf_ease'):
                try:
                    mode = self.kf_ease.get()
                except Exception:
                    mode = 'linear'
            a = self._ease_factor(max(0.0, min(1.0, a)), mode)
            for k, v0 in p0.items():
                v1 = p1.get(k, v0)
                try:
                    v0f = float(v0); v1f = float(v1)
                    res[k] = v0f*(1.0-a) + v1f*a
                except Exception:
                    res[k] = v0
            return res
        except Exception:
            return p0 or {}

    def get_params_for_frame(self, frame_idx):
        base_now = self.collect_params()
        k0, k1 = self._neighbor_keys(frame_idx)
        if k0 is None and k1 is None:
            return base_now
        if k0 is not None and (k1 is None or int(k0.get('frame',0)) == int(k1.get('frame',0)) == int(frame_idx)):
            return k0.get('params', base_now)
        if k0 is None:
            return k1.get('params', base_now)
        if k1 is None:
            return k0.get('params', base_now)
        f0 = int(k0.get('frame',0)); f1 = int(k1.get('frame',0)); f = int(frame_idx)
        return self._interp_params(k0.get('params', base_now), k1.get('params', base_now), f0, f1, f)

    def get_style_for_frame(self, frame_idx):
        try:
            k0, k1 = self._neighbor_keys(frame_idx)
            if k0 is None and k1 is None:
                return self.selected_style.get()
            # prefer exact or previous keyframe's style
            if k0 is not None and int(k0.get('frame',0)) <= int(frame_idx):
                return k0.get('style', self.selected_style.get())
            if k1 is not None:
                return k1.get('style', self.selected_style.get())
        except Exception:
            pass
        return self.selected_style.get()

    def get_roi_for_frame(self, frame_idx):
        try:
            f = int(frame_idx)
        except Exception:
            f = 0
        try:
            if not self.keyframes:
                return None
            lst = sorted(self.keyframes, key=lambda x: int(x.get('frame', 0)))
            exact = next((it for it in lst if int(it.get('frame', 0)) == f and it.get('roi')), None)
            if exact:
                return self._copy_roi_dict(exact.get('roi'))
            prev = None
            nxt = None
            for it in lst:
                fr = int(it.get('frame', 0))
                if fr < f and it.get('roi') is not None:
                    prev = it
                elif fr > f and it.get('roi') is not None:
                    nxt = it
                    break
            if prev and nxt:
                roi0 = self._copy_roi_dict(prev.get('roi'))
                roi1 = self._copy_roi_dict(nxt.get('roi'))
                if roi0 is None and roi1 is None:
                    return None
                ease = prev.get('ease') or nxt.get('ease')
                if ease is None and hasattr(self, 'kf_ease'):
                    try:
                        ease = self.kf_ease.get()
                    except Exception:
                        ease = 'linear'
                frame_prev = int(prev.get('frame', f))
                frame_next = int(nxt.get('frame', f))
                return self._interp_roi_dict(roi0, roi1, frame_prev, frame_next, f, ease)
            if prev and prev.get('roi') is not None:
                return self._copy_roi_dict(prev.get('roi'))
            if nxt and nxt.get('roi') is not None:
                return self._copy_roi_dict(nxt.get('roi'))
            return None
        except Exception:
            return None

    def save_keyframes(self):
        try:
            import json
            path = filedialog.asksaveasfilename(title="Save Keyframes", defaultextension=".json", initialdir=self.presets_dir,
                                                filetypes=[("JSON","*.json"),("All files","*.*")])
            if not path:
                return
            data = {"keyframes": list(self.keyframes or [])}
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
            self.status_label.configure(text=f"Keyframes saved: {os.path.basename(path)}")
        except Exception as e:
            self._safe_messagebox_showerror("Save Keyframes", str(e))

    def load_keyframes(self):
        try:
            import json
            path = filedialog.askopenfilename(title="Load Keyframes", initialdir=self.presets_dir,
                                              filetypes=[("JSON","*.json"),("All files","*.*")])
            if not path:
                return
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            kf = data.get('keyframes', data)
            if isinstance(kf, list):
                self.keyframes = kf
                self.update_kf_list()
                try:
                    self.draw_kf_ticks()
                except Exception:
                    pass
                try:
                    cur = int(self.scrub_var.get() or 0)
                    self._update_kf_buttons(cur)
                    self._refresh_preview_frame(cur)
                except Exception:
                    pass
                self._update_clipboard_buttons()
                self.status_label.configure(text=f"Keyframes loaded: {os.path.basename(path)}")
            else:
                self._safe_messagebox_showerror("Load Keyframes", "Invalid keyframes file.")
        except Exception as e:
            self._safe_messagebox_showerror("Load Keyframes", str(e))

    def toggle_preview(self):
        if not self.video_path:
            messagebox.showwarning("No video", "Please load a video first for preview.")
            self._record_action("Preview requires a loaded video.")
            return
        if self.stop_preview:
            # stop preview
            self.stop_preview = False
            try:
                self.play_pause_btn.configure(text="Play")
            except Exception:
                pass
            self.status_label.configure(text="Preview paused.")
        else:
            # start preview thread
            self.stop_preview = True
            # clear any stale queue items
            with self.preview_queue.mutex:
                self.preview_queue.queue.clear()
            # request seek to current timeline position at start
            try:
                self.scrub_request = int(self.scrub_var.get() or 0)
            except Exception:
                self.scrub_request = None
            t = threading.Thread(target=self._preview_worker, daemon=True)
            t.start()
            try:
                self.play_pause_btn.configure(text="Pause")
            except Exception:
                pass
            self.status_label.configure(text="Preview playing...")

    def _preview_worker(self):
        """
        Producer thread: reads frames, applies lightweight styling, and enqueues PIL images into preview_queue.
        GUI main thread consumes preview_queue and updates the canvas (avoids direct Tk calls from this thread).
        The worker keeps a small buffer and uses last_good frame to avoid black flashes.
        """
        cap = None
        try:
            import cv2
            import collections
            import numpy as np

            # reset temporal state in filters and engine
            try:
                from filters import reset_temporal
                reset_temporal()
            except Exception:
                pass
            try:
                if hasattr(self.engine, 'reset_temporal'):
                    self.engine.reset_temporal()
            except Exception:
                pass

            cap = cv2.VideoCapture(self.video_path)
            frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if not cap.isOpened():
                raise RuntimeError("Cannot open video for preview.")
            self._last_active_frame_sent = None

            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            try:
                sel_fps = int(getattr(self, "preview_fps_value", 12))
            except Exception:
                sel_fps = 12
            preview_fps = max(4, min(sel_fps, int(max(4, min(60, fps)))))
            delay = 1.0 / float(preview_fps)
            self._preview_delay = delay

            buffer_size = max(1, int(min(24, max(1, getattr(self, "_preview_buffer_len", preview_fps)))))
            initial_seek_idx = None
            try:
                if self.scrub_request is not None:
                    initial_seek_idx = int(self.scrub_request)
                    self.scrub_request = None
            except Exception:
                initial_seek_idx = None
            reverse_mode = bool(self.reverse_enabled.get()) and frame_count > 0

            if reverse_mode:
                self._preview_buffer_len = 1
                self._preview_buffer_resize = False
                import collections
                times = collections.deque(maxlen=60)

                current_idx = frame_count - 1 if frame_count > 0 else 0
                if initial_seek_idx is not None:
                    current_idx = max(0, min(frame_count - 1, initial_seek_idx)) if frame_count > 0 else 0
                last_good_frame = None
                last_good_idx = None

                def _seek_frame(idx):
                    try:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    except Exception:
                        try:
                            fps0 = fps or 25.0
                            ms = int((idx / max(1.0, float(fps0))) * 1000)
                            cap.set(cv2.CAP_PROP_POS_MSEC, ms)
                        except Exception:
                            pass

                def _read_frame(idx):
                    if frame_count <= 0:
                        return False, None, idx
                    if idx < 0 or idx >= frame_count:
                        idx = idx % frame_count
                    _seek_frame(idx)
                    ret, fr = cap.read()
                    if not ret or fr is None:
                        return False, None, idx
                    return True, fr, idx

                while self.stop_preview:
                    if getattr(self, "_preview_buffer_resize", False):
                        self._preview_buffer_resize = False
                    try:
                        if self.scrub_request is not None:
                            req = int(self.scrub_request)
                            self.scrub_request = None
                            if frame_count > 0:
                                current_idx = max(0, min(frame_count - 1, req))
                    except Exception:
                        pass

                    ret, frame, frame_idx = _read_frame(current_idx)
                    current_idx = (frame_idx - 1) % frame_count if frame_count > 0 else 0
                    if not ret or frame is None:
                        if last_good_frame is not None:
                            frame = last_good_frame.copy()
                            frame_idx = last_good_idx if last_good_idx is not None else 0
                        else:
                            import numpy as np
                            frame = np.zeros((360, 640, 3), dtype=np.uint8)
                            frame_idx = 0
                    else:
                        last_good_frame = frame
                        last_good_idx = frame_idx

                    try:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                        if bool(self.rotate_enabled.get()):
                            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                    except Exception:
                        pass

                    try:
                        params = self.collect_params() if hasattr(self, "collect_params") else {}
                    except Exception:
                        params = {}
                    roi_data = None
                    params_use = params
                    style_use = None
                    params_payload = {}
                    roi_payload = None

                    pos_now = frame_idx
                    self._current_preview_frame_index = pos_now
                    try:
                        params_use = self.get_params_for_frame(pos_now)
                    except Exception:
                        params_use = params
                    try:
                        roi_data = self.get_roi_for_frame(pos_now)
                    except Exception:
                        roi_data = None
                    try:
                        style_use = self.get_style_for_frame(pos_now)
                    except Exception:
                        style_use = self.selected_style.get()

                    try:
                        t0 = time.time()
                        preview_frame = self.engine.process_frame(frame, style_use, self.overlays, self.templates, params=params_use, preview=True)
                        t1 = time.time()
                    except Exception:
                        preview_frame = frame
                        t1 = t0 = time.time()
                    try:
                        import copy as _copy
                        params_payload = _copy.deepcopy(params_use) if isinstance(params_use, dict) else {}
                        roi_payload = _copy.deepcopy(roi_data) if isinstance(roi_data, dict) else None
                    except Exception:
                        params_payload = dict(params_use) if isinstance(params_use, dict) else {}
                        roi_payload = roi_data
                    last_sent = getattr(self, "_last_active_frame_sent", None)
                    if last_sent != pos_now:
                        self._last_active_frame_sent = pos_now
                        self.ui_queue.put({
                            'active_frame': pos_now,
                            'active_params': params_payload,
                            'active_style': style_use,
                            'active_roi': roi_payload
                        })

                    try:
                        mask = self._get_roi_mask_for_frame(preview_frame, roi_override=roi_data, frame_index=pos_now)
                        if mask is not None:
                            import numpy as _np
                            m3 = _np.dstack([mask, mask, mask])
                            preview_frame = (preview_frame.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                            preview_info = (roi_data or {}).get('preview') if roi_data else None
                            overlay_enabled = bool((preview_info or {}).get('enabled', bool(self.roi_preview_enabled.get())))
                            overlay_opacity = float((preview_info or {}).get('opacity', self.roi_preview_opacity.get()))
                            if overlay_enabled and overlay_opacity > 0.0:
                                preview_frame = self._apply_roi_overlay(preview_frame, mask, overlay_opacity)
                    except Exception:
                        pass

                    try:
                        pil_img = Image.fromarray(preview_frame[..., ::-1])
                    except Exception:
                        pil_img = Image.fromarray(frame[..., ::-1])

                    try:
                        if not self.preview_queue.full():
                            self.preview_queue.put_nowait(pil_img)
                        else:
                            try:
                                _ = self.preview_queue.get_nowait()
                                self.preview_queue.put_nowait(pil_img)
                            except Exception:
                                pass
                    except Exception:
                        pass

                    if bool(self.bench_enabled.get()):
                        try:
                            dt = (t1 - t0) * 1000.0
                            times.append(dt)
                            avg = sum(times)/max(1,len(times))
                            fps_now = 1000.0/avg if avg > 0 else 0.0
                            self.ui_queue.put({'bench': {'ms': f"{dt:.1f}", 'avg': f"{avg:.1f}", 'fps': f"{fps_now:.1f}"}})
                        except Exception:
                            pass

                    try:
                        self.ui_queue.put({'scrub': pos_now})
                    except Exception:
                        pass

                    time.sleep(getattr(self, "_preview_delay", delay))
            else:
                buf = collections.deque(maxlen=buffer_size)
                self._preview_buffer_len = buffer_size
                self._preview_buffer_resize = False
                last_good = None

                # Seek to requested frame before prefill to avoid jumping forward
                if initial_seek_idx is not None:
                    try:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, initial_seek_idx)
                    except Exception:
                        try:
                            fps0 = cap.get(cv2.CAP_PROP_FPS) or 25.0
                            ms = int((initial_seek_idx / max(1.0, float(fps0))) * 1000)
                            cap.set(cv2.CAP_PROP_POS_MSEC, ms)
                        except Exception:
                            pass
                    ret, f = cap.read()
                    if ret:
                        buf.append(f)
                        last_good = f
                        try:
                            pil_img0 = Image.fromarray(f[..., ::-1])
                            if not self.preview_queue.full():
                                self.preview_queue.put_nowait(pil_img0)
                        except Exception:
                            pass
                    else:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ret, f = cap.read()
                        if ret:
                            buf.append(f)
                            last_good = f
                else:
                    for _ in range(buffer_size):
                        ret, f = cap.read()
                        if not ret:
                            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                            ret, f = cap.read()
                            if not ret:
                                break
                        buf.append(f)
                        last_good = f

                    if len(buf) == 0:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ret, f = cap.read()
                        if ret:
                            buf.append(f)
                            last_good = f

                import collections
                times = collections.deque(maxlen=60)
                while self.stop_preview:
                    if getattr(self, "_preview_buffer_resize", False):
                        try:
                            new_size = max(1, int(min(24, max(1, getattr(self, "_preview_buffer_len", buffer_size)))))
                        except Exception:
                            new_size = buffer_size
                        if new_size != buffer_size:
                            buf = collections.deque(buf, maxlen=new_size)
                            buffer_size = new_size
                        self._preview_buffer_resize = False
                    try:
                        if self.scrub_request is not None:
                            idx = max(0, int(self.scrub_request))
                            self.scrub_request = None
                            try:
                                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                            except Exception:
                                try:
                                    fps0 = cap.get(cv2.CAP_PROP_FPS) or 25.0
                                    ms = int((idx / max(1.0, float(fps0))) * 1000)
                                    cap.set(cv2.CAP_PROP_POS_MSEC, ms)
                                except Exception:
                                    pass
                            try:
                                buf.clear()
                            except Exception:
                                buf = collections.deque(maxlen=buffer_size)
                            last_good = None
                            for _ in range(buffer_size):
                                r2, f2 = cap.read()
                                if not r2:
                                    break
                                buf.append(f2)
                                last_good = f2
                            try:
                                pos_now = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                                self.ui_queue.put({'scrub': pos_now})
                            except Exception:
                                pass
                    except Exception:
                        pass
                    if len(buf) > 0:
                        frame = buf.popleft()
                        last_good = frame
                    else:
                        if last_good is not None:
                            frame = last_good.copy()
                        else:
                            import numpy as np
                            frame = np.zeros((360, 640, 3), dtype=np.uint8)
                    try:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                        if bool(self.rotate_enabled.get()):
                            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                    except Exception:
                        pass

                    try:
                        params = self.collect_params() if hasattr(self, "collect_params") else {}
                    except Exception:
                        params = {}
                    roi_data = None
                    params_use = params
                    style_use = None
                    params_payload = {}
                    roi_payload = None

                    try:
                        t0 = time.time()
                        try:
                            pos_now = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                            self._current_preview_frame_index = pos_now
                        except Exception:
                            pos_now = None
                        frame_idx = pos_now if pos_now is not None else 0
                        if pos_now is not None:
                            params_use = self.get_params_for_frame(pos_now)
                            roi_data = self.get_roi_for_frame(pos_now)
                        else:
                            params_use = params
                            roi_data = self.get_roi_for_frame(frame_idx)
                        style_use = self.get_style_for_frame(frame_idx)
                        preview_frame = self.engine.process_frame(frame, style_use, self.overlays, self.templates, params=params_use, preview=True)
                        t1 = time.time()
                        try:
                            import copy as _copy
                            params_payload = _copy.deepcopy(params_use) if isinstance(params_use, dict) else {}
                            roi_payload = _copy.deepcopy(roi_data) if isinstance(roi_data, dict) else None
                        except Exception:
                            params_payload = dict(params_use) if isinstance(params_use, dict) else {}
                            roi_payload = roi_data
                        if pos_now is not None:
                            last_sent = getattr(self, "_last_active_frame_sent", None)
                            if last_sent != pos_now:
                                self._last_active_frame_sent = pos_now
                                self.ui_queue.put({
                                    'active_frame': pos_now,
                                    'active_params': params_payload,
                                    'active_style': style_use,
                                    'active_roi': roi_payload
                                })
                    except Exception:
                        preview_frame = frame
                        t1 = t0 = time.time()
                        pos_now = None
                        frame_idx = 0

                    try:
                        frame_idx = pos_now if pos_now is not None else 0
                        mask = self._get_roi_mask_for_frame(preview_frame, roi_override=roi_data, frame_index=frame_idx)
                        if mask is not None:
                            import numpy as _np
                            m3 = _np.dstack([mask, mask, mask])
                            preview_frame = (preview_frame.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                            preview_info = (roi_data or {}).get('preview') if roi_data else None
                            overlay_enabled = bool((preview_info or {}).get('enabled', bool(self.roi_preview_enabled.get())))
                            overlay_opacity = float((preview_info or {}).get('opacity', self.roi_preview_opacity.get()))
                            if overlay_enabled and overlay_opacity > 0.0:
                                preview_frame = self._apply_roi_overlay(preview_frame, mask, overlay_opacity)
                    except Exception:
                        pass

                    try:
                        pil_img = Image.fromarray(preview_frame[..., ::-1])
                    except Exception:
                        pil_img = Image.fromarray(frame[..., ::-1])

                    try:
                        if not self.preview_queue.full():
                            self.preview_queue.put_nowait(pil_img)
                        else:
                            try:
                                _ = self.preview_queue.get_nowait()
                                self.preview_queue.put_nowait(pil_img)
                            except Exception:
                                pass
                    except Exception:
                        pass

                    try:
                        if bool(self.bench_enabled.get()):
                            dt = (t1 - t0) * 1000.0
                            times.append(dt)
                            avg = sum(times)/max(1,len(times))
                            fps_now = 1000.0/avg if avg > 0 else 0.0
                            self.ui_queue.put({'bench': {'ms': f"{dt:.1f}", 'avg': f"{avg:.1f}", 'fps': f"{fps_now:.1f}"}})
                    except Exception:
                        pass

                    try:
                        ret, f = cap.read()
                        if not ret:
                            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                            ret, f = cap.read()
                        if ret:
                            buf.append(f)
                            last_good = f
                            try:
                                pos = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
                                self.ui_queue.put({'scrub': pos})
                            except Exception:
                                pass
                    except Exception:
                        pass

                    time.sleep(getattr(self, "_preview_delay", delay))


        except Exception as e:
            print("Preview worker error:", e)
        finally:
            if cap:
                try:
                    cap.release()
                except Exception:
                    pass
            # ensure flag and button reset on exit (on main thread)
            self.stop_preview = False
            try:
                self.root.after(0, lambda: self.play_pause_btn.configure(text="Play"))
            except Exception:
                pass

    def start_conversion_thread(self):
        if not self.video_path:
            messagebox.showerror("Error", "No video loaded.")
            return
        if self.export_format.get() == "Transparent PNG (original)":
            self.start_cutout_export()
            return
        style = self.selected_style.get()
        if face_overlay_requires_overlay(style) and len(self.overlays) == 0:
            messagebox.showerror("Error", "Face Overlay requires at least one PNG overlay. Load overlays first.")
            return
        if style_transfer_requires_template(style) and len(self.templates) == 0:
            messagebox.showerror("Error", "Style Transfer requires at least one template image. Load templates first.")
            return

        try:
            basename = (self.export_basename.get() or "").strip()
        except Exception:
            basename = ""
        if not basename:
            suggested = os.path.splitext(os.path.basename(self.video_path))[0] if self.video_path else "export"
            response = simpledialog.askstring("Export Name", "Enter base file name:", initialvalue=suggested, parent=self.root)
            if response is None or not response.strip():
                self.status_label.configure(text="Export cancelled (no name).")
                return
            basename = response.strip()
            self.export_basename.set(basename)
        try:
            self.settings["export_basename"] = basename
            save_settings(self.settings)
        except Exception:
            pass

        self.convert_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_label.configure(text="Starting conversion...")
        thread = threading.Thread(target=self._convert_worker, daemon=True)
        self._stop_requested = False
        thread.start()

    def request_stop(self):
        self._stop_requested = True
        self.status_label.configure(text="Stop requested...")

    def _convert_worker(self):
        import cv2
        try:
            video = self.video_path
            # reset temporal state for conversion run
            try:
                from filters import reset_temporal
                reset_temporal()
            except Exception:
                pass
            try:
                if hasattr(self.engine, 'reset_temporal'):
                    self.engine.reset_temporal()
            except Exception:
                pass
            props = read_video_properties(video)
            total_frames = props["frame_count"]
            fps = props["fps"]
            w = props["width"]
            h = props["height"]
            try:
                self.total_frames = int(total_frames)
                # reflect in timeline if not already
                self.scrub_scale.configure(to=max(0, int(total_frames)-1))
            except Exception:
                pass
            source_dir = os.path.dirname(video)
            try:
                raw_style = self.selected_style.get()
            except Exception:
                raw_style = "style"
            safe_style = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw_style))
            try:
                custom_base = (self.export_basename.get() or "").strip()
            except Exception:
                custom_base = ""
            if not custom_base:
                custom_base = os.path.splitext(os.path.basename(video))[0]
            safe_base = re.sub(r"[^A-Za-z0-9_-]+", "_", custom_base) or "export"
            # export format
            fmt = (self.export_format.get() if hasattr(self, 'export_format') else "MP4 (H.264)")
            out_base_noext = f"{safe_base}_{safe_style}"
            # path by format
            if self.output_dir and os.path.isdir(self.output_dir):
                base_path = os.path.join(self.output_dir, out_base_noext)
            else:
                base_path = os.path.join(source_dir, out_base_noext)
            use_png_frames = (fmt == "PNG Frames")
            use_gif = (fmt == "GIF")
            if use_png_frames:
                out_name = self._auto_version_path(base_path + "_frames", is_dir=True)
                try:
                    os.makedirs(out_name, exist_ok=True)
                except Exception:
                    pass
            elif use_gif:
                out_name = self._auto_version_path(base_path + ".gif")
            else:
                ext_out = ".avi" if fmt == "AVI (MJPG)" else ".mp4"
                out_name = self._auto_version_path(base_path + ext_out)
            # Robust writer init (prefer imageio for Torch on MP4)
            use_imageio = False
            writer_io = None
            is_torch = False
            try:
                is_torch = (self.engine_name.get() == "Torch")
            except Exception:
                is_torch = False
            if is_torch and (not use_png_frames) and fmt == "MP4 (H.264)":
                try:
                    import imageio
                    writer_io = imageio.get_writer(out_name, fps=(fps or 25.0), codec='libx264')
                    use_imageio = True
                    out = None
                    self.ui_queue.put({ _STATUS: "Torch export via imageio (libx264)." })
                except Exception:
                    writer_io = None
                    use_imageio = False
                    out = None
            if not use_imageio and not use_png_frames:
                if fmt == "AVI (MJPG)":
                    fourcc = cv2.VideoWriter_fourcc(*'MJPG')
                    out = cv2.VideoWriter(out_name, fourcc, fps or 25.0, (w, h))
                else:
                    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                    out = cv2.VideoWriter(out_name, fourcc, fps or 25.0, (w, h))
                if not out or not out.isOpened():
                    try:
                        if fmt == "AVI (MJPG)":
                            fourcc2 = cv2.VideoWriter_fourcc(*'MJPG')
                        else:
                            fourcc2 = cv2.VideoWriter_fourcc(*'avc1')
                        out = cv2.VideoWriter(out_name, fourcc2, fps or 25.0, (w, h))
                    except Exception:
                        out = None
                if (not out or not out.isOpened()) and not use_imageio and fmt == "MP4 (H.264)":
                    try:
                        import imageio
                        writer_io = imageio.get_writer(out_name, fps=(fps or 25.0), codec='libx264')
                        use_imageio = True
                        out = None
                        self.ui_queue.put({ _STATUS: "Using imageio (libx264) video writer." })
                    except Exception:
                        writer_io = None
                        use_imageio = False
                        out = None
                        self.ui_queue.put({ _STATUS: "Failed to create video writer." })
            cap = cv2.VideoCapture(video)
            start_time = time.time()
            # start position option
            start_idx = 0
            try:
                if bool(self.start_from_scrub.get()):
                    start_idx = int(self.scrub_var.get() or 0)
            except Exception:
                start_idx = 0
            try:
                if start_idx > 0:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, start_idx)
            except Exception:
                pass

            frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or total_frames or 0)
            reverse_mode = bool(self.reverse_enabled.get()) and frame_count > 0
            start_idx = 0

            def _seek_frame(idx):
                try:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                except Exception:
                    try:
                        fps0 = fps or 25.0
                        ms = int((idx / max(1.0, float(fps0))) * 1000)
                        cap.set(cv2.CAP_PROP_POS_MSEC, ms)
                    except Exception:
                        pass

            if reverse_mode and frame_count > 0:
                if bool(self.start_from_scrub.get()):
                    start_idx = max(0, min(frame_count - 1, int(self.scrub_var.get() or 0)))
                else:
                    start_idx = frame_count - 1
                indices = list(range(start_idx, -1, -1))
                total_iters = len(indices)
                processed_count = 0
                for cur_idx in indices:
                    if getattr(self, "_stop_requested", False):
                        self.ui_queue.put({ _STATUS: "Conversion stopped by user." })
                        break
                    _seek_frame(cur_idx)
                    ret, frame = cap.read()
                    if not ret:
                        continue

                    try:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                        if bool(self.rotate_enabled.get()):
                            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                    except Exception:
                        pass

                    cur_pos = int(cur_idx)
                    params = self.get_params_for_frame(cur_pos)
                    try:
                        t0 = time.time()
                        style_use = self.get_style_for_frame(cur_pos)
                        processed = self.engine.process_frame(frame, style_use, self.overlays, self.templates, params=params, preview=False)
                        t1 = time.time()
                    except Exception:
                        processed = frame
                        t1 = t0 = time.time()
                    try:
                        roi_data = self.get_roi_for_frame(cur_pos)
                        mask = self._get_roi_mask_for_frame(processed, roi_override=roi_data, frame_index=cur_pos)
                        if mask is not None:
                            import numpy as _np
                            m3 = _np.dstack([mask, mask, mask])
                            processed = (processed.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                    except Exception:
                        pass
                    try:
                        import numpy as _np
                        if processed is None:
                            processed = frame
                        if processed.dtype != _np.uint8:
                            try:
                                processed = _np.nan_to_num(processed, nan=0.0, posinf=255.0, neginf=0.0)
                            except Exception:
                                pass
                            processed = _np.clip(processed, 0, 255).astype(_np.uint8)
                        if processed.ndim == 2 or (processed.ndim == 3 and processed.shape[2] == 1):
                            processed = cv2.cvtColor(processed, cv2.COLOR_GRAY2BGR)
                        if processed.ndim == 3 and processed.shape[2] > 3:
                            processed = processed[:, :, :3]
                        if processed.shape[:2] != (h, w):
                            processed = cv2.resize(processed, (w, h), interpolation=cv2.INTER_LINEAR)
                        processed = _np.ascontiguousarray(processed)
                    except Exception:
                        pass
                    if use_png_frames:
                        try:
                            import imageio.v3 as iio
                            pos = cur_pos + 1
                            fname = f"{out_base_noext}__frame{pos}.png"
                            fpath = os.path.join(out_name, fname)
                            iio.imwrite(fpath, processed[..., ::-1])
                        except Exception:
                            pass
                    elif (fmt == "GIF") and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    elif use_imageio and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    else:
                        out.write(processed)
                    processed_count += 1
                    progress = processed_count / max(1, total_iters) * 100
                    elapsed = time.time() - start_time
                    remaining = elapsed / max(1, processed_count) * (total_iters - processed_count) if processed_count else 0
                    self.ui_queue.put({ _PROGRESS: progress, _ETA: human_seconds(int(remaining)), _STATUS: f"Rendering frame {cur_pos+1}/{total_frames}" })
                    try:
                        if bool(self.bench_enabled.get()):
                            dt = (t1 - t0) * 1000.0
                            self.ui_queue.put({'bench': {'ms': f"{dt:.1f}", 'avg': f"--", 'fps': f"--"}})
                    except Exception:
                        pass
            else:
                frames_to_process = max(0, int(total_frames) - int(start_idx))
                for i in range(frames_to_process):
                    if getattr(self, "_stop_requested", False):
                        self.ui_queue.put({ _STATUS: "Conversion stopped by user." })
                        break
                    ret, frame = cap.read()
                    if not ret:
                        break
    
                    # Apply mirror / flip / rotate to the raw frame before style application
                    try:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                        if bool(self.rotate_enabled.get()):
                            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                    except Exception:
                        pass
    
                    # params + keyframes at this frame for batch
                    cur_pos = int(start_idx + i)
                    params = self.get_params_for_frame(cur_pos)
                    try:
                        t0 = time.time()
                        style_use = self.get_style_for_frame(cur_pos)
                        processed = self.engine.process_frame(frame, style_use, self.overlays, self.templates, params=params, preview=False)
                        t1 = time.time()
                    except Exception:
                        processed = frame
                        t1 = t0 = time.time()
                    # ROI composite if enabled
                    try:
                        roi_data = self.get_roi_for_frame(cur_pos)
                        mask = self._get_roi_mask_for_frame(processed, roi_override=roi_data, frame_index=cur_pos)
                        if mask is not None:
                            import numpy as _np
                            m3 = _np.dstack([mask, mask, mask])
                            processed = (processed.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                    except Exception:
                        pass
                    # Ensure contiguous uint8 and correct size
                    try:
                        import numpy as _np
                        if processed is None:
                            processed = frame
                        # sanitize values and dtype
                        if processed.dtype != _np.uint8:
                            try:
                                processed = _np.nan_to_num(processed, nan=0.0, posinf=255.0, neginf=0.0)
                            except Exception:
                                pass
                            processed = _np.clip(processed, 0, 255).astype(_np.uint8)
                        # ensure 3 channels BGR
                        if processed.ndim == 2 or (processed.ndim == 3 and processed.shape[2] == 1):
                            processed = cv2.cvtColor(processed, cv2.COLOR_GRAY2BGR)
                        if processed.ndim == 3 and processed.shape[2] > 3:
                            processed = processed[:, :, :3]
                        # resize to writer size
                        if processed.shape[:2] != (h, w):
                            processed = cv2.resize(processed, (w, h), interpolation=cv2.INTER_LINEAR)
                        processed = _np.ascontiguousarray(processed)
                    except Exception:
                        pass
                    if use_png_frames:
                        try:
                            import imageio.v3 as iio
                            pos = start_idx + i + 1
                            fname = f"{out_base_noext}__frame{pos}.png"
                            fpath = os.path.join(out_name, fname)
                            iio.imwrite(fpath, processed[..., ::-1])
                        except Exception:
                            pass
                    elif (fmt == "GIF") and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    elif use_imageio and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])  # BGR->RGB
                        except Exception:
                            pass
                    else:
                        out.write(processed)
                    if (i % max(1, int(max(1, frames_to_process) / 200))) == 0 or i == frames_to_process - 1:
                        progress = (i+1) / max(1, frames_to_process) * 100
                        elapsed = time.time() - start_time
                        remaining = elapsed / (i+1) * (frames_to_process - i - 1) if (i+1) > 0 else 0
                        self.ui_queue.put({ _PROGRESS: progress, _ETA: human_seconds(int(remaining)), _STATUS: f"Rendering frame {start_idx+i+1}/{total_frames}" })
                    # Benchmark
                    try:
                        if bool(self.bench_enabled.get()):
                            dt = (t1 - t0) * 1000.0
                            # Use progress as tick to update avg per window
                            self.ui_queue.put({'bench': {'ms': f"{dt:.1f}", 'avg': f"--", 'fps': f"--"}})
                    except Exception:
                        pass
                cap.release()
                if not use_png_frames:
                    try:
                        if use_imageio and writer_io is not None:
                            writer_io.close()
                        elif out is not None:
                            out.release()
                    except Exception:
                        pass
            # Optional muxing of original audio into the rendered video
            if (fmt == "MP4 (H.264)") and (not getattr(self, "_stop_requested", False)) and bool(self.mux_audio.get()):
                try:
                    muxed = self._mux_audio(out_name, video, reverse_audio=reverse_mode)
                    if muxed and os.path.exists(muxed):
                        # replace original rendered file with muxed file for convenience
                        try:
                            os.replace(muxed, out_name)
                        except Exception:
                            pass
                except Exception as _e:
                    # non-fatal; keep video-only output
                    pass
            if not getattr(self, "_stop_requested", False):
                self.ui_queue.put({ _STATUS: f"Saved: {out_name}", _PROGRESS: 100, _ETA: "0s" })
                messagebox.showinfo("Done", f"Video saved as:\n{out_name}")
                # Post-render: open output folder if enabled
                try:
                    if bool(self.open_after.get()):
                        out_dir = os.path.dirname(out_name) or os.getcwd()
                        open_folder(out_dir)
                except Exception:
                    pass
                # remember last output and enable open button
                try:
                    self.last_output_file = out_name
                    self.open_file_btn.configure(state="normal")
                except Exception:
                    pass
        except Exception as e:
            messagebox.showerror("Error during conversion", str(e))
            self.ui_queue.put({ _STATUS: "Error during conversion." })
        finally:
            self.convert_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")

    def _update_theme_bg_button_state(self):
        try:
            btn = self.theme_bg_btn
        except AttributeError:
            return
        theme = ""
        try:
            theme = (self.theme_name.get() or "").lower()
        except Exception:
            theme = ""
        if theme in self._user_theme_keys:
            try:
                btn.configure(state="normal")
            except Exception:
                pass
        else:
            try:
                btn.configure(state="disabled")
            except Exception:
                pass

    def _resolve_theme_background(self, theme_lower: str):
        try:
            theme_lower = (theme_lower or "").lower()
        except Exception:
            theme_lower = ""
        for display, mode in self.generated_theme_modes.items():
            if theme_lower == display.lower():
                return "generated", mode
        candidates: List[str] = []
        if theme_lower == "space":
            for name in ("theme_space_background.png", "theme_space_background.jpg", "theme_space_background.jpeg"):
                candidates.append(os.path.join(self.assets_dir, name))
                if getattr(self, "themes_dir", None):
                    candidates.append(os.path.join(self.themes_dir, name))
        elif any(theme_lower == pic.lower() for pic in self.picture_themes):
            base_name = theme_lower.replace(" ", "_")
            for ext in ("png", "jpg", "jpeg", "bmp", "gif"):
                fname = f"theme_{base_name}_background.{ext}"
                candidates.append(os.path.join(self.assets_dir, fname))
                if getattr(self, "themes_dir", None):
                    candidates.append(os.path.join(self.themes_dir, fname))
        elif theme_lower in self._user_theme_keys:
            key = self._user_theme_keys[theme_lower]
            stored = self.settings.get(key)
            if stored:
                candidates.append(stored)
            if getattr(self, "themes_dir", None):
                candidates.append(os.path.join(self.themes_dir, f"{theme_lower.replace(' ', '_')}_background.png"))
        for path in candidates:
            try:
                if path and os.path.exists(path):
                    return "path", path
            except Exception:
                continue
        return None, None

    def _stop_theme_animation(self):
        if self._theme_anim_after is not None:
            try:
                self.root.after_cancel(self._theme_anim_after)
            except Exception:
                pass
            self._theme_anim_after = None
        self._theme_anim_mode = None
        self._theme_anim_phase = 0.0
        self._bg_render_image = None

    def _clear_theme_background(self):
        self._stop_theme_animation()
        self._has_theme_background = False
        self._bg_source_image = None
        self._bg_source_path = None
        self._bg_photo = None
        self._bg_last_size = (0, 0)
        self._bg_generated_base = None
        self._bg_generated_mode = None
        self._bg_generated_seed = None
        if self._theme_bg_label is not None:
            try:
                self._theme_bg_label.configure(image="")
            except Exception:
                pass

    def _update_theme_background_image(self, event=None):
        if not self._has_theme_background or self._theme_bg_label is None:
            return
        source = self._bg_render_image or self._bg_source_image
        if source is None:
            return
        try:
            width = self.root.winfo_width()
            height = self.root.winfo_height()
        except Exception:
            return
        if width <= 1 or height <= 1:
            return
        if (width, height) == self._bg_last_size:
            return
        try:
            resized = source.resize((width, height), Image.LANCZOS)
        except Exception:
            return
        try:
            self._bg_photo = ImageTk.PhotoImage(resized)
            self._theme_bg_label.configure(image=self._bg_photo)
            self._theme_bg_label.lower()
            try:
                self.main_paned.lift()
            except Exception:
                pass
            self._bg_last_size = (width, height)
        except Exception:
            pass

    def _set_theme_background(self, path: Optional[str]):
        if not path:
            self._clear_theme_background()
            return
        try:
            if self._bg_source_path == path and self._bg_source_image is not None:
                self._has_theme_background = True
                self._update_theme_background_image()
                return
            with Image.open(path) as img:
                self._bg_source_image = img.convert("RGB")
            self._bg_source_path = path
            self._bg_generated_base = None
            self._bg_generated_mode = None
            self._bg_generated_seed = None
            self._has_theme_background = True
            self._bg_last_size = (0, 0)
            self._update_theme_background_image()
        except Exception:
            self._clear_theme_background()
            return
        self._configure_theme_animation(self._active_theme)

    def _set_theme_background_generated(self, mode: str):
        if not mode:
            self._clear_theme_background()
            return
        mode_lower = (mode or "").lower()
        try:
            image = self._generate_background_image(mode_lower)
        except Exception:
            image = None
        if image is None:
            self._clear_theme_background()
            return
        self._stop_theme_animation()
        self._bg_source_image = image
        self._bg_generated_base = image.copy()
        self._bg_generated_mode = mode_lower
        self._bg_generated_seed = time.time()
        self._bg_source_path = f"generated:{mode_lower}"
        self._has_theme_background = True
        self._bg_last_size = (0, 0)
        self._bg_render_image = None
        self._update_theme_background_image()
        self._configure_theme_animation(mode_lower)

    def _generate_background_image(self, mode: str) -> Optional[Image.Image]:
        try:
            width = max(640, int(self.root.winfo_width()))
            height = max(480, int(self.root.winfo_height()))
        except Exception:
            width, height = 1280, 720
        if width <= 0 or height <= 0:
            width, height = 1280, 720
        mode = (mode or "").lower()
        if mode == "gradient":
            top = (40, 70, 140)
            bottom = (140, 60, 190)
            image = Image.new("RGB", (width, height))
            draw = ImageDraw.Draw(image)
            for y in range(height):
                t = y / max(1, height - 1)
                color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
                draw.line([(0, y), (width, y)], fill=color)
            return image
        if mode == "hueshift":
            colors = [(255, 120, 150), (120, 180, 255), (120, 255, 200)]
            image = Image.new("RGB", (width, height))
            draw = ImageDraw.Draw(image)
            band = height / max(1, len(colors) - 1)
            for y in range(height):
                idx = int(y / band)
                idx = max(0, min(len(colors) - 2, idx))
                frac = (y - idx * band) / max(1, band)
                c1 = colors[idx]
                c2 = colors[idx + 1]
                color = tuple(int(c1[i] * (1 - frac) + c2[i] * frac) for i in range(3))
                draw.line([(0, y), (width, y)], fill=color)
            return image
        if mode == "noise":
            base = Image.effect_noise((width, height), 90).convert("RGB")
            base = ImageEnhance.Color(base).enhance(1.6)
            base = ImageEnhance.Brightness(base).enhance(1.1)
            return base
        return None

    def _generate_background_frame(self, mode: str, phase: float) -> Optional[Image.Image]:
        try:
            width = max(640, int(self.root.winfo_width()))
            height = max(480, int(self.root.winfo_height()))
        except Exception:
            width, height = 1280, 720
        mode = (mode or "").lower()
        if mode == "gradient":
            top = (60 + 40 * math.sin(phase * 0.9), 90 + 40 * math.cos(phase * 0.7), 170 + 30 * math.sin(phase))
            bottom = (150 + 50 * math.sin(phase * 1.1 + 1.2), 70 + 30 * math.cos(phase * 0.6 + 0.8), 210 + 20 * math.sin(phase * 0.8))
            image = Image.new("RGB", (width, height))
            draw = ImageDraw.Draw(image)
            for y in range(height):
                t = (y / max(1, height - 1))
                color = tuple(int(max(0, min(255, top[i] * (1 - t) + bottom[i] * t))) for i in range(3))
                draw.line([(0, y), (width, y)], fill=color)
            return image
        if mode == "hueshift":
            base = self._bg_generated_base or self._generate_background_image(mode)
            if base is None:
                return None
            base = base.convert("HSV")
            h, s, v = base.split()
            shift = int((math.sin(phase * 0.8) + 1.0) * 40)
            h = h.point(lambda px, sh=shift: (px + sh) % 256)
            s = s.point(lambda px: max(0, min(255, int(px * (0.9 + 0.1 * math.sin(phase))))))
            return Image.merge("HSV", (h, s, v)).convert("RGB")
        if mode == "noise":
            sigma = 60 + 40 * (math.sin(phase * 1.3) + 1.0)
            noise = Image.effect_noise((width, height), sigma).convert("RGB")
            noise = ImageEnhance.Color(noise).enhance(1.6)
            noise = ImageEnhance.Brightness(noise).enhance(1.15)
            base = self._bg_generated_base or noise
            blend = 0.25 + 0.15 * (math.sin(phase * 1.7) + 1.0) / 2.0
            return Image.blend(base, noise, max(0.05, min(0.65, blend)))
        return None

    def _configure_theme_animation(self, theme_lower: str):
        self._stop_theme_animation()
        if not self._has_theme_background or not theme_lower:
            self._bg_render_image = None
            self._update_theme_background_image()
            return
        mode = theme_lower.lower()
        animated_modes = {"space", "gradient", "hueshift", "noise"}
        if mode in animated_modes:
            self._theme_anim_mode = mode
            self._theme_anim_phase = 0.0
            self._theme_animation_tick()
        else:
            self._bg_render_image = None
            self._update_theme_background_image()

    def _theme_animation_tick(self):
        if self._theme_anim_mode is None or self._bg_source_image is None:
            self._theme_anim_after = None
            self._bg_render_image = None
            self._update_theme_background_image()
            return
        try:
            phase = self._theme_anim_phase
            speed = 0.06 * max(0.1, min(5.0, float(self.theme_anim_speed.get() or 1.0)))
            self._theme_anim_phase = (phase + speed) % (2 * math.pi)
            base = self._bg_source_image
            img = base
            if self._theme_anim_mode in {"gradient", "hueshift", "noise"}:
                frame = self._generate_background_frame(self._theme_anim_mode, phase)
                if frame is not None:
                    img = frame
                    try:
                        self._bg_generated_base = frame.copy()
                    except Exception:
                        self._bg_generated_base = frame
            elif self._theme_anim_mode == "space":
                sat = 0.9 + 0.1 * math.sin(phase * 2.0)
                bright = 0.95 + 0.04 * math.cos(phase * 1.5)
                img = ImageEnhance.Color(base).enhance(sat)
                img = ImageEnhance.Brightness(img).enhance(bright)
            self._bg_render_image = img
        except Exception:
            self._bg_render_image = None
            self._theme_anim_mode = None
        self._update_theme_background_image()
        if self._theme_anim_mode is not None:
            try:
                self._theme_anim_after = self.root.after(66, self._theme_animation_tick)
            except Exception:
                self._theme_anim_after = None

    def _store_user_theme_background(self, theme_lower: str, source_path: str) -> Optional[str]:
        try:
            theme_lower = (theme_lower or "").lower()
        except Exception:
            return None
        if not source_path or not os.path.exists(source_path):
            return None
        dest_dir = getattr(self, "themes_dir", None)
        if not dest_dir or not os.path.isdir(dest_dir):
            return source_path
        safe_name = theme_lower.replace(" ", "_")
        dest_path = os.path.join(dest_dir, f"{safe_name}_background.png")
        try:
            with Image.open(source_path) as img:
                img.convert("RGB").save(dest_path)
        except Exception:
            return None
        return dest_path

    def choose_theme_background(self):
        theme = ""
        try:
            theme = (self.theme_name.get() or "")
        except Exception:
            theme = ""
        theme_lower = theme.lower()
        if theme_lower not in self._user_theme_keys:
            if hasattr(self, "status_label"):
                try:
                    self.status_label.configure(text="Theme background is editable for User themes only.")
                except Exception:
                    pass
            return
        file_path = filedialog.askopenfilename(
            title=f"Select background for {theme}",
            filetypes=[("Image Files", "*.png;*.jpg;*.jpeg;*.bmp;*.gif"), ("All Files", "*.*")]
        )
        if not file_path:
            return
        stored_path = self._store_user_theme_background(theme_lower, file_path)
        if not stored_path:
            if hasattr(self, "status_label"):
                try:
                    self.status_label.configure(text="Failed to store theme background.")
                except Exception:
                    pass
            return
        key = self._user_theme_keys.get(theme_lower)
        if key:
            try:
                self.settings[key] = stored_path
                save_settings(self.settings)
            except Exception:
                pass
        self._set_theme_background(stored_path)
        if hasattr(self, "status_label"):
            try:
                self.status_label.configure(text=f"{theme} background updated.")
            except Exception:
                pass
        self._refresh_theme_options()
        self._update_theme_bg_button_state()
        try:
            self.apply_theme()
        except Exception:
            pass

    def _on_root_configure(self, event=None):
        if self._has_theme_background:
            self._update_theme_background_image()

    def apply_theme(self):
        """
        Apply theme across the whole widget tree. When nightmode is True:
         - root background turns fully black
         - attempt to make all text white
         - adapt frames, listboxes, scales, canvas, and other widgets
        """
        # Map selected theme to colors
        self._update_theme_bg_button_state()
        theme_original = self.theme_name.get() or "Night"
        theme = theme_original.lower()
        self._active_theme = theme
        night = True
        bg_kind, bg_value = self._resolve_theme_background(theme)
        if bg_kind == "path":
            self._set_theme_background(bg_value)
        elif bg_kind == "generated":
            self._set_theme_background_generated(bg_value)
        else:
            self._clear_theme_background()
        if theme == "day":
            bg = self.day_bg; fg = self.day_fg; panel_bg = self.day_panel_bg; btn_bg = self.day_btn_bg; entry_bg = self.day_entry_bg
            self.nightmode.set(False)
            night = False
        elif theme == "night":
            bg = self.night_bg; fg = self.night_fg; panel_bg = self.night_panel_bg; btn_bg = self.night_btn_bg; entry_bg = self.night_entry_bg
            self.nightmode.set(True)
        elif theme == "nacht":
            # blue background with yellow text
            bg = "#001a33"; panel_bg = "#002244"; fg = "#FFD700"; btn_bg = "#0b2a4d"; entry_bg = "#00121f"
            self.nightmode.set(True)
        elif theme == "robot":
            # gray with red text
            bg = "#2b2b2b"; panel_bg = "#3a3a3a"; fg = "#ff4444"; btn_bg = "#444444"; entry_bg = "#2b2b2b"
            self.nightmode.set(True)
        elif theme == "ocean":
            bg = "#0a192f"; panel_bg = "#112240"; fg = "#64ffda"; btn_bg = "#0b2a4d"; entry_bg = "#0a192f"
            self.nightmode.set(True)
        elif theme == "forest":
            bg = "#0b1f0b"; panel_bg = "#143d14"; fg = "#b8ffb8"; btn_bg = "#1f5c1f"; entry_bg = "#0b1f0b"
            self.nightmode.set(True)
        elif theme == "purple":
            bg = "#1a1026"; panel_bg = "#2a1640"; fg = "#e0b3ff"; btn_bg = "#3a1f5c"; entry_bg = "#1a1026"
            self.nightmode.set(True)
        elif theme == "hicontrast":
            bg = "#000000"; panel_bg = "#000000"; fg = "#ffff00"; btn_bg = "#202020"; entry_bg = "#000000"
            self.nightmode.set(True)
        else:
            bg = self.night_bg; fg = self.night_fg; panel_bg = self.night_panel_bg; btn_bg = self.night_btn_bg; entry_bg = self.night_entry_bg
            self.nightmode.set(True)
            night = True

        # Additional themes
        if theme == "solarized":
            # Solarized Dark-ish
            bg = "#002b36"; panel_bg = "#073642"; fg = "#93a1a1"; btn_bg = "#073642"; entry_bg = "#002b36"; night = True
        elif theme == "dracula":
            bg = "#282a36"; panel_bg = "#1e1f29"; fg = "#f8f8f2"; btn_bg = "#44475a"; entry_bg = "#282a36"; night = True
        elif theme == "nord":
            bg = "#2e3440"; panel_bg = "#3b4252"; fg = "#eceff4"; btn_bg = "#434c5e"; entry_bg = "#2e3440"; night = True
        elif theme == "monokai":
            bg = "#272822"; panel_bg = "#1e1f1a"; fg = "#f8f8f2"; btn_bg = "#3e3d32"; entry_bg = "#272822"; night = True
        elif theme == "sunset":
            bg = "#1b1a2e"; panel_bg = "#16213e"; fg = "#e94560"; btn_bg = "#0f3460"; entry_bg = "#1b1a2e"; night = True
        elif theme == "pastel":
            bg = "#f7f1ff"; panel_bg = "#f1e7ff"; fg = "#4b4453"; btn_bg = "#e8daff"; entry_bg = "#ffffff"; night = False
        elif theme == "matrix":
            bg = "#02110b"; panel_bg = "#062c1a"; fg = "#86ff70"; btn_bg = "#0a3d26"; entry_bg = "#02110b"; night = True
        elif theme == "cyberpunk":
            bg = "#150021"; panel_bg = "#1f0233"; fg = "#ff71ce"; btn_bg = "#3f0d7a"; entry_bg = "#150021"; night = True
        elif theme == "slate":
            bg = "#1c1f24"; panel_bg = "#252a31"; fg = "#d0d7e2"; btn_bg = "#323845"; entry_bg = "#1c1f24"; night = True
        elif theme == "mint":
            bg = "#e0fff6"; panel_bg = "#c8f5ea"; fg = "#225f4d"; btn_bg = "#b2eadc"; entry_bg = "#ffffff"; night = False
        elif theme == "space":
            bg = "#060b1d"; panel_bg = "#0e1a33"; fg = "#d5e2ff"; btn_bg = "#1b2f5c"; entry_bg = "#09132a"; night = True
        elif theme in {"user 1", "user 2", "user 3"}:
            bg = "#101010"; panel_bg = "#181818"; fg = "#f2f2f2"; btn_bg = "#252525"; entry_bg = "#101010"; night = True

        if self._bg_source_image is not None and bg_kind in {"path", "generated"}:
            try:
                stats = ImageStat.Stat(self._bg_source_image)
                mean = stats.mean[:3]
                def clamp(val):
                    return max(0, min(255, int(round(val))))
                base_rgb = tuple(clamp(v) for v in mean)
                luminance = 0.2126 * base_rgb[0] + 0.7152 * base_rgb[1] + 0.0722 * base_rgb[2]
                fg = "#101010" if luminance > 155 else "#f5f7fb"
                def mix(rgb, factor, offset=0.0):
                    return tuple(clamp(rgb[i] * factor + offset) for i in range(3))
                def rgb_hex(rgb):
                    return "#%02x%02x%02x" % rgb
                bg = rgb_hex(base_rgb)
                panel_bg = rgb_hex(mix(base_rgb, 0.75, 18))
                btn_bg = rgb_hex(mix(base_rgb, 0.6, 12))
                entry_bg = rgb_hex(mix(base_rgb, 0.85, 18))
                night = luminance <= 155
                self.nightmode.set(night)
                dark_mix = tuple(max(0, int(c * 0.45)) for c in base_rgb)
                self.kf_bar_color = rgb_hex(dark_mix)
            except Exception:
                self.kf_bar_color = "#101010"
        else:
            base_rgb = self._hex_to_rgb(panel_bg)
            self.kf_bar_color = self._rgb_to_hex(tuple(max(0, int(c * 0.5)) for c in base_rgb))
        canvas_bg = bg

        # root background
        try:
            self.root.configure(bg=bg)
        except Exception:
            pass

        # configure custom ttk styles dynamically
        try:
            # Frame / LabelFrame
            self.style.configure('Custom.TFrame', background=panel_bg)
            self.style.configure('Custom.TLabelframe', background=panel_bg)
            self.style.configure('Custom.TLabelframe.Label', background=panel_bg, foreground=fg)
            self.style.configure('Custom.SectionHeader.TFrame', background=panel_bg)
            self.style.configure('Custom.SectionHeader.TLabel', background=panel_bg, foreground=fg)
            self.style.configure('Custom.SectionBody.TFrame', background=panel_bg)
            # Labels
            self.style.configure('Custom.TLabel', background=panel_bg, foreground=fg)
            # Buttons
            self.style.configure('Custom.TButton', background=btn_bg, foreground=fg)
            # Checkbutton
            self.style.configure('Custom.TCheckbutton', background=panel_bg, foreground=fg)
            # Progressbar
            self.style.configure('Custom.Horizontal.TProgressbar', troughcolor=panel_bg, background="#4CAF50")
            # Entry
            self.style.configure('Custom.TEntry', fieldbackground=entry_bg, background=entry_bg, foreground=fg)
            # Combobox
            self.style.configure('Custom.TCombobox', fieldbackground=entry_bg, background=entry_bg, foreground=fg)
            # Paned window and notebook
            self.style.configure('Custom.TPanedwindow', background=panel_bg)
            self.style.configure('Custom.TNotebook', background=panel_bg, bordercolor=panel_bg)
            self.style.configure('Custom.TNotebook.Tab', background=panel_bg, foreground=fg, padding=4)
            self.style.map('Custom.TNotebook.Tab',
                           background=[('selected', btn_bg), ('active', btn_bg)],
                           foreground=[('selected', fg), ('active', fg)])
        except Exception:
            try:
                panel_plain = panel_bg[:7]
                btn_plain = btn_bg[:7]
                entry_plain = entry_bg[:7]
                self.style.configure('Custom.TFrame', background=panel_plain)
                self.style.configure('Custom.TLabelframe', background=panel_plain)
                self.style.configure('Custom.TLabelframe.Label', background=panel_plain, foreground=fg)
                self.style.configure('Custom.SectionHeader.TFrame', background=panel_plain)
                self.style.configure('Custom.SectionHeader.TLabel', background=panel_plain, foreground=fg)
                self.style.configure('Custom.SectionBody.TFrame', background=panel_plain)
                self.style.configure('Custom.TLabel', background=panel_plain, foreground=fg)
                self.style.configure('Custom.TButton', background=btn_plain, foreground=fg)
                self.style.configure('Custom.TCheckbutton', background=panel_plain, foreground=fg)
                self.style.configure('Custom.Horizontal.TProgressbar', troughcolor=panel_plain, background="#4CAF50")
                self.style.configure('Custom.TEntry', fieldbackground=entry_plain, background=entry_plain, foreground=fg)
                self.style.configure('Custom.TCombobox', fieldbackground=entry_plain, background=entry_plain, foreground=fg)
                self.style.configure('Custom.TPanedwindow', background=panel_plain)
                self.style.configure('Custom.TNotebook', background=panel_plain, bordercolor=panel_plain)
                self.style.configure('Custom.TNotebook.Tab', background=panel_plain, foreground=fg, padding=4)
                self.style.map('Custom.TNotebook.Tab',
                               background=[('selected', btn_plain), ('active', btn_plain)],
                               foreground=[('selected', fg), ('active', fg)])
            except Exception:
                pass

        # Recursively set bg/fg on widgets (try/except each)
        def recurse_config(widget):
            for child in widget.winfo_children():
                try:
                    # Specific Tk widgets
                    if isinstance(child, tk.Listbox):
                        child.configure(bg=panel_bg, fg=fg, selectbackground="#444444" if night else "#cfe2ff", selectforeground=fg)
                    elif isinstance(child, tk.Canvas):
                        preview_canvas = getattr(self, "canvas", None)
                        if preview_canvas is not None and child is preview_canvas:
                            child.configure(bg="#000000")
                        else:
                            child.configure(bg=panel_bg, highlightbackground=panel_bg)
                    elif isinstance(child, tk.Scale):
                        child.configure(bg=panel_bg, fg=fg, highlightbackground=panel_bg)
                    elif isinstance(child, tk.Text):
                        child.configure(bg=entry_bg, fg=fg, insertbackground=fg)
                    else:
                        # Try generic config for ttk and tk widgets
                        try:
                            child.configure(background=panel_bg, foreground=fg)
                        except Exception:
                            try:
                                child.configure(bg=panel_bg, fg=fg)
                            except Exception:
                                pass
                except Exception:
                    pass

                # Some ttk widgets need explicit style assignment
                try:
                    if isinstance(child, ttk.Label):
                        cur_style = ""
                        try:
                            cur_style = child.cget("style")
                        except Exception:
                            cur_style = ""
                        if cur_style not in ("Custom.SectionHeader.TLabel",):
                            child.configure(style='Custom.TLabel')
                    if isinstance(child, ttk.Button):
                        child.configure(style='Custom.TButton')
                    if isinstance(child, ttk.Entry):
                        child.configure(style='Custom.TEntry')
                    if isinstance(child, ttk.Combobox):
                        child.configure(style='Custom.TCombobox')
                    if isinstance(child, ttk.Frame):
                        cur_style = ""
                        try:
                            cur_style = child.cget("style")
                        except Exception:
                            cur_style = ""
                        if cur_style not in ("Custom.SectionHeader.TFrame", "Custom.SectionBody.TFrame"):
                            child.configure(style='Custom.TFrame')
                    if isinstance(child, ttk.LabelFrame):
                        child.configure(style='Custom.TLabelframe')
                    if isinstance(child, ttk.Checkbutton):
                        child.configure(style='Custom.TCheckbutton')
                    if isinstance(child, ttk.Panedwindow):
                        child.configure(style='Custom.TPanedwindow')
                    if isinstance(child, ttk.Notebook):
                        child.configure(style='Custom.TNotebook')
                except Exception:
                    pass

                # Recurse
                recurse_config(child)
        try:
            recurse_config(self.root)
        except Exception:
            pass

        try:
            if hasattr(self, "left_canvas"):
                self.left_canvas.configure(bg=canvas_bg, highlightbackground=canvas_bg)
        except Exception:
            pass
        try:
            if hasattr(self, "theme_bg_btn"):
                self.theme_bg_btn.configure(style="Custom.TButton")
        except Exception:
            pass

        # Ensure some specific widgets get explicit colors
        try:
            self.vid_label.configure(foreground=fg)
        except Exception:
            pass
        try:
            self.style_hint.configure(foreground=fg)
        except Exception:
            pass
        try:
            self.status_label.configure(foreground=fg, background=bg)
        except Exception:
            pass
        try:
            self.progress_label.configure(foreground=fg)
            self.eta_label.configure(foreground=fg)
            self.preview_fps_label.configure(foreground=fg)
        except Exception:
            pass

        # Adjust overlay/template listboxes explicitly
        try:
            self.overlay_listbox.configure(bg=panel_bg, fg=fg, selectbackground="#444444" if night else "#cfe2ff")
            self.template_listbox.configure(bg=panel_bg, fg=fg, selectbackground="#444444" if night else "#cfe2ff")
            if hasattr(self, "recent_projects_list"):
                self.recent_projects_list.configure(bg=panel_bg, fg=fg, selectbackground="#444444" if night else "#cfe2ff")
        except Exception:
            pass

        # Force redraw (some platforms need update)
        try:
            self.root.update_idletasks()
        except Exception:
            pass

        if theme in self._user_theme_keys and bg_kind != "path" and hasattr(self, "status_label"):
            try:
                self.status_label.configure(text=f"Set a background for {theme_original} via Theme Background...")
            except Exception:
                pass

        # persist theme
        try:
            self.settings["theme"] = self.theme_name.get()
            save_settings(self.settings)
        except Exception:
            pass

    def on_theme_change(self):
        try:
            print(f"[GUI] Theme changed to {self.theme_name.get()}")
        except Exception:
            pass
        self.apply_theme()
        self.update_system_info()

    def _cycle_theme(self):
        try:
            themes = [
                "Day","Night","Nacht","Robot","Ocean","Forest","Purple","HiContrast",
                "Solarized","Dracula","Nord","Monokai","Sunset","Pastel",
                "Matrix","Cyberpunk","Slate","Mint","Space","User 1","User 2","User 3"
            ]
            cur = self.theme_name.get()
            if cur not in themes:
                nxt = "Night"
            else:
                nxt = themes[(themes.index(cur)+1) % len(themes)]
            self.theme_name.set(nxt)
            self.apply_theme()
            self.update_system_info()
        except Exception:
            pass

    # ---------------- Preview helpers and output directory ----------------
    def _on_preview_fps_change(self):
        try:
            val = int(self.preview_fps.get())
        except Exception:
            val = int(getattr(self, "preview_fps_value", 12))
        val = max(4, min(60, val))
        try:
            self.preview_fps.set(val)
        except Exception:
            pass
        self.preview_fps_value = val
        self.preview_fps_label.configure(text=f"Preview FPS: {val}")
        try:
            self._preview_delay = 1.0 / float(val)
        except Exception:
            pass
        self._preview_buffer_len = max(1, min(24, int(val)))
        self._preview_buffer_resize = True
        try:
            self.settings["preview_fps"] = val
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def _on_preview_scale_change(self, *_):
        try:
            val = int(self.preview_scale.get())
        except Exception:
            val = 100
        val = max(25, min(100, val))
        try:
            self.preview_scale.set(val)
        except Exception:
            pass
        try:
            self.preview_scale_label.configure(text=f"{val}%")
        except Exception:
            pass
        self._preview_scale_factor = max(0.25, min(1.0, val / 100.0))
        try:
            self.settings["preview_scale"] = val
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def save_snapshot(self):
        if self.last_preview_pil is None:
            self.status_label.configure(text="No preview image to save.")
            return
        try:
            import datetime
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"snapshot_{ts}.png"
            initdir = self.last_snapshot_dir if self.last_snapshot_dir and os.path.isdir(self.last_snapshot_dir) else self.snapshots_dir
            path = filedialog.asksaveasfilename(title="Save Snapshot",
                                                defaultextension=".png",
                                                initialdir=initdir,
                                                initialfile=default_name,
                                                filetypes=[("PNG","*.png"),("JPEG","*.jpg;*.jpeg"),("All files","*.*")])
            if not path:
                return
            ext = os.path.splitext(path)[1].lower()
            # Try imageio for gif/webp
            if ext in (".gif", ".webp"):
                try:
                    import numpy as _np
                    import imageio.v3 as iio
                    arr = _np.array(self.last_preview_pil.convert('RGB'))
                    iio.imwrite(path, arr)
                except Exception:
                    self.last_preview_pil.save(path)
            else:
                fmt = "PNG" if ext in ("", ".png") else ("JPEG" if ext in (".jpg", ".jpeg") else None)
                if fmt:
                    self.last_preview_pil.save(path, format=fmt)
                else:
                    self.last_preview_pil.save(path)
            self.status_label.configure(text=f"Snapshot saved: {os.path.basename(path)}")
            self.last_snapshot_dir = os.path.dirname(path)
            self.settings["last_snapshot_dir"] = self.last_snapshot_dir
            save_settings(self.settings)
        except Exception as e:
            self.status_label.configure(text=f"Snapshot error: {e}")

    def choose_output_dir(self):
        initdir = self.output_dir if self.output_dir and os.path.isdir(self.output_dir) else self.output_default_dir
        path = filedialog.askdirectory(title="Choose Output Directory", initialdir=initdir)
        if path:
            self.output_dir = path
            try:
                self.output_dir_label.configure(text=self.output_dir)
            except Exception:
                pass
            self.settings["last_output_dir"] = self.output_dir
            save_settings(self.settings)
        else:
            # no change
            pass

    # --------- Scrub handler ---------
    def on_scrub(self, pos:int):
        try:
            # clamp to range
            idx = int(max(0, pos))
            if self.total_frames > 0:
                idx = min(idx, self.total_frames - 1)
            # reflect in label immediately
            self._update_scrub_percent(idx)
            try:
                self._update_kf_buttons(idx)
            except Exception:
                pass
            # Update preview or queue seek
            try:
                self._refresh_preview_frame(idx)
            except Exception:
                pass
            self._record_action(f"Timeline set to frame {idx}")
        except Exception:
            self.scrub_request = None

    def _update_scrub_percent(self, idx: int):
        try:
            total = int(self.total_frames)
            if total and total > 1:
                pct = int(round((idx / float(total - 1)) * 100.0))
            else:
                pct = 0
            self.scrub_pct_label.configure(text=f"{pct}%")
        except Exception:
            try:
                self.scrub_pct_label.configure(text="0%")
            except Exception:
                pass

    def _update_kf_buttons(self, idx: int):
        try:
            has = False
            if hasattr(self, 'keyframes') and isinstance(self.keyframes, list):
                for it in self.keyframes:
                    try:
                        if int(it.get('frame', -1)) == int(idx):
                            has = True
                            break
                    except Exception:
                        pass
            state = "normal" if has else "disabled"
            self.kf_del_btn.configure(state=state)
            try:
                self.kf_copy_btn.configure(state=state)
                self.kf_cut_btn.configure(state=state)
            except Exception:
                pass
        except Exception:
            pass

    # --- Param drag preview ---
    def on_param_drag_start(self, key):
        try:
            self._param_drag_active = True
            self.on_param_drag(key)
        except Exception:
            pass

    def on_param_drag(self, key):
        try:
            idx = int(self.scrub_var.get() or 0)
            # Live preview of current frame with current params
            self._show_frame_at(idx)
        except Exception:
            pass

    def on_param_drag_end(self, key):
        try:
            self._param_drag_active = False
            # If preview is running, no need to update; otherwise keep last shown
        except Exception:
            pass

    def add_keyframe_at_current(self):
        try:
            idx = int(self.scrub_var.get() or 0)
            if not hasattr(self, 'keyframes') or not isinstance(self.keyframes, list):
                self.keyframes = []
            params_now = self.collect_params()
            roi_now = self._collect_roi_settings()
            style_now = self.selected_style.get()
            # remove existing key at this frame
            self.keyframes = [it for it in self.keyframes if int(it.get('frame',-1)) != idx]
            self.keyframes.append({"frame": idx, "params": params_now, "roi": roi_now, "style": style_now, "ease": self.kf_ease.get() if hasattr(self,'kf_ease') else 'linear'})
            self._update_kf_buttons(idx)
            self.update_kf_list()
            self._refresh_preview_frame(idx)
            self.status_label.configure(text=f"Keyframe set at {idx}")
            self._mark_dirty()
        except Exception as e:
            self.status_label.configure(text=f"Keyframe add error: {e}")

    def delete_keyframe_at_current(self):
        try:
            idx = int(self.scrub_var.get() or 0)
            if not hasattr(self, 'keyframes') or not isinstance(self.keyframes, list):
                return
            n0 = len(self.keyframes)
            self.keyframes = [it for it in self.keyframes if int(it.get('frame',-1)) != idx]
            changed = (len(self.keyframes) != n0)
            self._update_kf_buttons(idx)
            if changed:
                self.status_label.configure(text=f"Keyframe(s) removed at {idx}")
                self._mark_dirty()
                self._refresh_preview_frame(idx)
            self.update_kf_list()
        except Exception as e:
            self.status_label.configure(text=f"Keyframe delete error: {e}")

    def update_kf_list(self):
        try:
            self.kf_list.delete(0, 'end')
            lst = sorted(self.keyframes or [], key=lambda x: int(x.get('frame',0)))
            for it in lst:
                fr = int(it.get('frame',0))
                pcount = len((it.get('params') or {}).keys())
                style = it.get('style') or ''
                self.kf_list.insert('end', f"frame {fr} {('['+style+'] ') if style else ''}({pcount} params)")
            # redraw HUD ticks
            self.draw_kf_ticks()
        except Exception:
            pass

    def _on_kf_select(self):
        try:
            sel = self.kf_list.curselection()
            if sel:
                s = self.kf_list.get(sel[0])
                # parse frame number
                try:
                    fr = int(s.split()[1])
                except Exception:
                    fr = None
                if fr is not None:
                    self._update_kf_buttons(fr)
        except Exception:
            pass

    def kf_selected_frame(self):
        try:
            sel = self.kf_list.curselection()
            if not sel:
                return None
            s = self.kf_list.get(sel[0])
            return int(s.split()[1])
        except Exception:
            return None

    def _get_keyframe_at(self, frame_idx):
        try:
            if not isinstance(self.keyframes, list):
                return None
            for it in self.keyframes:
                try:
                    if int(it.get('frame', -1)) == int(frame_idx):
                        return it
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def copy_keyframe(self):
        try:
            frame = self.kf_selected_frame()
            if frame is None:
                frame = int(self.scrub_var.get() or 0)
            kf = self._get_keyframe_at(frame)
            if not kf:
                self.status_label.configure(text="No keyframe to copy at current position.")
                return
            import copy as _copy
            self.keyframe_clipboard = _copy.deepcopy(kf)
            self._update_clipboard_buttons()
            self.status_label.configure(text=f"Keyframe copied from frame {frame}")
            self._mark_dirty()
        except Exception as e:
            self.status_label.configure(text=f"Keyframe copy error: {e}")

    def cut_keyframe(self):
        try:
            frame = self.kf_selected_frame()
            if frame is None:
                frame = int(self.scrub_var.get() or 0)
            kf = self._get_keyframe_at(frame)
            if not kf:
                self.status_label.configure(text="No keyframe to cut at current position.")
                return
            import copy as _copy
            self.keyframe_clipboard = _copy.deepcopy(kf)
            self.keyframes = [it for it in self.keyframes if int(it.get('frame', -1)) != frame]
            self.update_kf_list()
            self._update_kf_buttons(frame)
            self._update_clipboard_buttons()
            self.status_label.configure(text=f"Keyframe cut from frame {frame}")
            self._mark_dirty()
            self._refresh_preview_frame(frame)
        except Exception as e:
            self.status_label.configure(text=f"Keyframe cut error: {e}")

    def paste_keyframe(self):
        try:
            if not self.keyframe_clipboard:
                self.status_label.configure(text="Keyframe clipboard is empty.")
                return
            import copy as _copy
            frame = int(self.scrub_var.get() or 0)
            new_kf = _copy.deepcopy(self.keyframe_clipboard)
            new_kf['frame'] = frame
            self.keyframes = [it for it in self.keyframes if int(it.get('frame', -1)) != frame]
            self.keyframes.append(new_kf)
            self.update_kf_list()
            self._update_kf_buttons(frame)
            self._update_clipboard_buttons()
            self.status_label.configure(text=f"Keyframe pasted at frame {frame}")
            self._mark_dirty()
            self._refresh_preview_frame(frame)
        except Exception as e:
            self.status_label.configure(text=f"Keyframe paste error: {e}")

    def kf_jump_to(self):
        fr = self.kf_selected_frame()
        if fr is None:
            return
        self.scrub_var.set(fr)
        self.on_scrub(fr)

    def kf_replace_selected(self):
        fr = self.kf_selected_frame()
        if fr is None:
            return
        try:
            params_now = self.collect_params()
            roi_now = self._collect_roi_settings()
            style_now = self.selected_style.get()
            # replace keyframe at frame fr
            self.keyframes = [it for it in self.keyframes if int(it.get('frame',-1)) != fr]
            self.keyframes.append({"frame": fr, "params": params_now, "roi": roi_now, "style": style_now, "ease": self.kf_ease.get() if hasattr(self,'kf_ease') else 'linear'})
            self.update_kf_list()
            self._update_kf_buttons(fr)
            self._refresh_preview_frame(fr)
            self.status_label.configure(text=f"Keyframe updated at {fr}")
            self._mark_dirty()
        except Exception as e:
            self.status_label.configure(text=f"Keyframe replace error: {e}")

    def kf_delete_selected(self):
        fr = self.kf_selected_frame()
        if fr is None:
            return
        try:
            n0 = len(self.keyframes)
            self.keyframes = [it for it in self.keyframes if int(it.get('frame',-1)) != fr]
            self.update_kf_list()
            self._update_kf_buttons(fr)
            if len(self.keyframes) != n0:
                self.status_label.configure(text=f"Keyframe removed at {fr}")
                self._mark_dirty()
                self._refresh_preview_frame(fr)
        except Exception as e:
            self.status_label.configure(text=f"Keyframe delete error: {e}")

    def draw_kf_ticks(self):
        try:
            self.kf_canvas.delete('all')
            total = int(self.total_frames) if getattr(self, 'total_frames', 0) else 0
            if not self.keyframes or total <= 1:
                return
            w = max(1, int(self.kf_canvas.winfo_width() or 1))
            h = int(self.kf_canvas.winfo_height() or 6)
            fill_color = getattr(self, 'kf_bar_color', '#101010')
            self.kf_canvas.create_rectangle(0, 0, w, h, fill=fill_color, outline='')
            for it in self.keyframes:
                fr = int(it.get('frame', 0))
                x = int(round((fr / float(total - 1)) * (w-1)))
                self.kf_canvas.create_line(x, 0, x, h, fill="#ffcc00")
        except Exception:
            pass

    def jump_by_percent(self, fraction: float):
        try:
            if fraction == 0:
                return
            if self.total_frames > 1:
                span = max(1, self.total_frames - 1)
                delta = int(round(span * fraction))
            else:
                try:
                    hi = int(self.scrub_scale.cget('to'))
                except Exception:
                    hi = 100
                delta = int(round(hi * fraction))
            if delta == 0:
                delta = 1 if fraction > 0 else -1
            self.nudge_scrub(delta)
        except Exception:
            pass

    def nudge_scrub(self, amount):
        try:
            # amount can be int delta or 'home'/'end'
            if amount == 'home':
                idx = 0
            elif amount == 'end':
                idx = max(0, (self.total_frames - 1) if self.total_frames else int(self.scrub_scale.cget('to')))
            else:
                cur = int(self.scrub_var.get() or 0)
                idx = cur + int(amount)
            if self.total_frames > 0:
                idx = max(0, min(idx, self.total_frames - 1))
            else:
                # unknown total -> clamp to widget range
                try:
                    hi = int(self.scrub_scale.cget('to'))
                except Exception:
                    hi = 100
                idx = max(0, min(idx, hi))
            self.scrub_var.set(idx)
            self._update_scrub_percent(idx)
            try:
                self._update_kf_buttons(idx)
            except Exception:
                pass
            try:
                self._refresh_preview_frame(idx)
            except Exception:
                pass
            self._record_action(f"Timeline set to frame {idx}")
        except Exception:
            pass

    def show_diagnostics(self):
        try:
            import platform, sys
            import cv2
            # Torch info
            try:
                import torch
                torch_info = f"torch {torch.__version__} | cuda_available={torch.cuda.is_available()} | device_count={torch.cuda.device_count() if hasattr(torch.cuda,'device_count') else 'n/a'}"

            except Exception as e:
                torch_info = f"torch unavailable: {e}"
            # OpenCV info
            try:
                cv_version = getattr(cv2, '__version__', 'unknown')
                cuda_count = cv2.cuda.getCudaEnabledDeviceCount() if hasattr(cv2, 'cuda') else 'n/a'
                cv_info = f"opencv {cv_version} | cuda_device_count={cuda_count}"
            except Exception as e:
                cv_info = f"opencv diagnostics failed: {e}"
            # Engine
            eng = self.engine_name.get()
            vram = self.use_vram.get()
            dev = getattr(self.engine, 'device', 'n/a')
            # System
            sys_info = f"python {sys.version.split()[0]} | {platform.system()} {platform.release()}"
            msg = (
                f"Engine: {eng} | use_vram={vram} | engine_device={dev}\n"
                f"Torch: {torch_info}\n"
                f"OpenCV: {cv_info}\n"
                f"System: {sys_info}"
            )
            print("[Diagnostics]\n" + msg)
            self._safe_messagebox_showinfo("Diagnostics", msg)
        except Exception as e:
            self._safe_messagebox_showerror("Diagnostics", str(e))

    def on_toggle_sysinfo(self):
        try:
            if bool(self.show_sysinfo.get()):
                try:
                    self.sysinfo_label.pack_info()
                except Exception:
                    self.sysinfo_label.pack(side="top", fill="x", pady=(0,6))
                self.update_system_info()
            else:
                try:
                    self.sysinfo_label.pack_forget()
                except Exception:
                    pass
        except Exception:
            pass

    # --------- ROI helpers ---------
    def _collect_roi_settings(self):
        try:
            res = {
                "mode": self.roi_mode.get(),
                "mask_path": self.roi_mask_path.get(),
                "mask_video_path": self.roi_mask_video_path.get() if hasattr(self, 'roi_mask_video_path') else "",
                "rect": {
                    "x": int(self.roi_rect_x.get() or 0),
                    "y": int(self.roi_rect_y.get() or 0),
                    "w": int(self.roi_rect_w.get() or 0),
                    "h": int(self.roi_rect_h.get() or 0),
                },
                "feather": int(self.roi_feather.get() or 0),
                "colorkey": {
                    "r": int(self.roi_ck_r.get() or 0),
                    "g": int(self.roi_ck_g.get() or 255),
                    "b": int(self.roi_ck_b.get() or 0),
                    "tol": int(self.roi_ck_tol.get() or 30),
                    "invert": bool(self.roi_ck_invert.get()),
                },
            }
            res["polylines"] = [
                {
                    "points": [tuple(map(int, pt)) for pt in (shape.get("points") or [])],
                    "feather": int(shape.get("feather", 0) or 0),
                }
                for shape in (self.roi_poly_shapes or [])
            ]
            res["preview"] = {
                "enabled": bool(self.roi_preview_enabled.get()),
                "opacity": float(self.roi_preview_opacity.get()),
            }
            res["auto"] = {
                "face_min": int(self.roi_face_min_size.get() or 48),
                "person_scale": float(self.roi_person_scale.get() or 1.05),
                "person_stride": int(self.roi_person_stride.get() or 8),
            }
            return res
        except Exception:
            return {}

    def _apply_roi_settings(self, data: dict):
        try:
            mode = data.get("mode")
            if mode:
                self.roi_mode.set(mode)
            mp = data.get("mask_path")
            if mp:
                try:
                    img = Image.open(mp).convert('L')
                    self._roi_mask_img = img
                    self.roi_mask_path.set(mp)
                    self.roi_mask_label.configure(text=os.path.basename(mp))
                except Exception:
                    pass
            mvp = data.get("mask_video_path")
            if mvp:
                self.roi_mask_video_path.set(mvp)
                self.roi_mask_video_label.configure(text=os.path.basename(mvp))
            rect = data.get("rect", {})
            try:
                self.roi_rect_x.set(int(rect.get("x", 0)))
                self.roi_rect_y.set(int(rect.get("y", 0)))
                self.roi_rect_w.set(int(rect.get("w", 0)))
                self.roi_rect_h.set(int(rect.get("h", 0)))
            except Exception:
                pass
            try:
                self.roi_feather.set(int(data.get("feather", 0)))
            except Exception:
                pass
            ck = data.get("colorkey", {})
            try:
                self.roi_ck_r.set(int(ck.get("r", 0)))
                self.roi_ck_g.set(int(ck.get("g", 255)))
                self.roi_ck_b.set(int(ck.get("b", 0)))
                self.roi_ck_tol.set(int(ck.get("tol", 30)))
                self.roi_ck_invert.set(bool(ck.get("invert", False)))
            except Exception:
                pass
        except Exception:
            pass
    def open_cutout_editor(self):
        if getattr(self, "_cutout_export_busy", False):
            messagebox.showinfo("Export running", "Stop or finish the current export before editing selections.")
            return
        if not self.video_path:
            messagebox.showinfo('Smart cutout', 'Load a video first.')
            return
        if self.stop_preview:
            self.toggle_preview()
        if self.cutout_editor and self.cutout_editor.window.winfo_exists():
            self.cutout_editor.window.lift()
            return
        try:
            if self.cutout_session is None:
                self.cutout_session = CutoutSession(self.video_path)
            from cutout_ui import CutoutEditor
            self.cutout_editor = CutoutEditor(self, self.cutout_session)
        except Exception as exc:
            messagebox.showerror('Smart cutout', str(exc))

    def start_cutout_export(self):
        session = self.cutout_session
        if session is None or len(session.status) != session.count:
            messagebox.showinfo('Transparent export', 'Open Smart cutout, save selection keyframes, then Track clip first.')
            return
        basename = re.sub(r'[^A-Za-z0-9_-]+', '_', self.export_basename.get().strip()) or 'cutout'
        directory = self.output_dir or os.path.dirname(self.video_path)
        destination = self._auto_version_path(os.path.join(directory, basename + '_rgba'), is_dir=True)
        options = dict(start=int(self.scrub_var.get()) if self.start_from_scrub.get() else 0,
                       reverse=bool(self.reverse_enabled.get()), mirror=bool(self.mirror_enabled.get()),
                       flip=bool(self.flip_enabled.get()), rotate=bool(self.rotate_enabled.get()))
        if not 0 <= options['start'] < session.count:
            messagebox.showerror('Transparent export', 'Start frame is outside the clip.')
            return
        self._stop_requested = False
        self._cutout_export_busy = True
        self.convert_btn.configure(state='disabled'); self.stop_btn.configure(state='normal')
        def worker():
            try:
                output = export_rgba(session, destination, **options,
                    cancelled=lambda: self._stop_requested,
                    progress=lambda a,b: self.ui_queue.put({_PROGRESS: a/b*100, _STATUS: f'Transparent frame {a}/{b}'}))
                self.ui_queue.put({'cutout_export_done': True, 'output': output, _STATUS: f'Saved transparent original pixels: {output}'})
            except Exception as exc:
                self.ui_queue.put({'cutout_export_done': True, _STATUS: f'Transparent export incomplete: {exc}'})
        threading.Thread(target=worker, daemon=True).start()

    def load_roi_mask(self):
        path = filedialog.askopenfilename(title="Select ROI Mask (PNG grayscale)", filetypes=[("PNG","*.png"),("All files","*.*")])
        if not path:
            return
        try:
            img = Image.open(path).convert('L')
            self._roi_mask_img = img
            self.roi_mask_path.set(path)
            self.roi_mode.set("Mask")
            self.roi_mask_label.configure(text=os.path.basename(path))
            self.status_label.configure(text=f"ROI mask loaded: {os.path.basename(path)}")
        except Exception as e:
            self.status_label.configure(text=f"ROI mask error: {e}")

    def load_roi_mask_video(self):
        path = filedialog.askopenfilename(title="Select ROI Mask Video (MP4)", filetypes=[("MP4","*.mp4"),("All files","*.*")])
        if not path:
            return
        try:
            import cv2
            cap = cv2.VideoCapture(path)
            ok, frame = cap.read()
            try:
                cap.release()
            except Exception:
                pass
            if not ok or frame is None:
                self.status_label.configure(text="ROI mask video read failed.")
                return
            # Convert first frame to grayscale mask
            import numpy as _np
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            # Save PNG in temp and load as PIL for consistency
            try:
                import imageio.v3 as iio
                tmp_name = os.path.join(self.tmp_dir if hasattr(self, 'tmp_dir') else os.getcwd(), "roi_mask_video_first.png")
                iio.imwrite(tmp_name, gray)
                img = Image.open(tmp_name).convert('L')
            except Exception:
                img = Image.fromarray(gray)
            self._roi_mask_img = img
            self.roi_mask_video_path.set(path)
            self.roi_mode.set("VideoMask")
            self.roi_mask_video_label.configure(text=os.path.basename(path))
            self.status_label.configure(text=f"ROI mask video loaded: {os.path.basename(path)} (using first frame)")
        except Exception as e:
            self.status_label.configure(text=f"ROI mask video error: {e}")

    def detect_faces_roi(self):
        if not self.video_path:
            self.status_label.configure(text="Load a video before detecting faces.")
            return
        idx = int(self.scrub_var.get() or 0)
        frame = self._read_frame_at(idx)
        if frame is None:
            self.status_label.configure(text="Unable to read frame for detection.")
            return
        try:
            min_size = max(16, int(self.roi_face_min_size.get() or 48))
        except Exception:
            min_size = 48
        try:
            faces = self._find_faces(frame, min_size)
            if not faces:
                self.status_label.configure(text="No faces detected for ROI.")
                return
            xs = [x for x, _, _, _ in faces]
            ys = [y for _, y, _, _ in faces]
            xw = [x + w for x, _, w, _ in faces]
            yh = [y + h for _, y, _, h in faces]
            h_frame, w_frame = frame.shape[:2]
            x0 = max(0, min(xs))
            y0 = max(0, min(ys))
            x1 = min(w_frame, max(xw))
            y1 = min(h_frame, max(yh))
            self.roi_mode.set("AutoFace")
            self.roi_face_min_size.set(min_size)
            self.roi_rect_x.set(int(x0))
            self.roi_rect_y.set(int(y0))
            self.roi_rect_w.set(int(max(1, x1 - x0)))
            self.roi_rect_h.set(int(max(1, y1 - y0)))
            self._mark_dirty()
            self.status_label.configure(text=f"Auto Face ROI enabled ({len(faces)} face(s)).")
            self._refresh_preview_frame(idx)
        except Exception as e:
            self.status_label.configure(text=f"Face detection error: {e}")

    def detect_person_roi(self):
        if not self.video_path:
            self.status_label.configure(text="Load a video before detecting persons.")
            return
        idx = int(self.scrub_var.get() or 0)
        frame = self._read_frame_at(idx)
        if frame is None:
            self.status_label.configure(text="Unable to read frame for detection.")
            return
        try:
            scale = float(self.roi_person_scale.get() or 1.05)
        except Exception:
            scale = 1.05
        try:
            stride = int(self.roi_person_stride.get() or 8)
        except Exception:
            stride = 8
        try:
            rects = self._find_persons(frame, scale=scale, stride=stride)
            if not rects:
                self.status_label.configure(text="No persons detected for ROI.")
                return
            xs = [x for x, _, _, _ in rects]
            ys = [y for _, y, _, _ in rects]
            xw = [x + w for x, _, w, _ in rects]
            yh = [y + h for _, y, _, h in rects]
            h_frame, w_frame = frame.shape[:2]
            x0 = max(0, min(xs))
            y0 = max(0, min(ys))
            x1 = min(w_frame, max(xw))
            y1 = min(h_frame, max(yh))
            self.roi_mode.set("AutoPerson")
            self.roi_person_scale.set(max(1.01, min(1.5, scale)))
            self.roi_person_stride.set(max(4, min(32, stride)))
            self.roi_rect_x.set(int(x0))
            self.roi_rect_y.set(int(y0))
            self.roi_rect_w.set(int(max(1, x1 - x0)))
            self.roi_rect_h.set(int(max(1, y1 - y0)))
            self._mark_dirty()
            self.status_label.configure(text=f"Auto Person ROI enabled ({len(rects)} region(s)).")
            self._refresh_preview_frame(idx)
        except Exception as e:
            self.status_label.configure(text=f"Person detection error: {e}")

    # --------- ROI polyline helpers ---------
    def _parse_polyline_points(self, text):
        pts = []
        for part in str(text).replace("\n", " ").split(";"):
            part = part.strip()
            if not part:
                continue
            if "," not in part:
                raise ValueError("Point missing comma.")
            x_str, y_str = part.split(",", 1)
            x = float(x_str.strip())
            y = float(y_str.strip())
            pts.append((int(round(x)), int(round(y))))
        if len(pts) < 3:
            raise ValueError("Polyline needs at least 3 points.")
        return pts

    def _update_polyline_listbox(self):
        try:
            self.roi_poly_listbox.delete(0, 'end')
            for idx, shape in enumerate(self.roi_poly_shapes):
                pts = shape.get("points", [])
                feather = shape.get("feather", 0)
                self.roi_poly_listbox.insert('end', f"{idx+1}: {len(pts)} pts, feather {feather}")
        except Exception:
            pass

    def add_polyline_roi(self):
        try:
            prompt = "Enter points as x,y; x,y; ..."
            pts_str = simpledialog.askstring("Add Polyline ROI", prompt, parent=self.root)
            if not pts_str:
                return
            points = self._parse_polyline_points(pts_str)
            feather = simpledialog.askinteger("Feather", "Feather (px):", parent=self.root, minvalue=0, maxvalue=256)
            shape = {"points": points, "feather": int(feather or 0)}
            self.roi_poly_shapes.append(shape)
            self._update_polyline_listbox()
            self._mark_dirty()
            self.status_label.configure(text=f"Polyline ROI added ({len(points)} pts).")
        except ValueError as e:
            messagebox.showerror("Polyline", str(e))
        except Exception as e:
            self.status_label.configure(text=f"Polyline add error: {e}")

    def edit_polyline_roi(self):
        try:
            sel = self.roi_poly_listbox.curselection()
            if not sel:
                self.status_label.configure(text="Select a polyline to edit.")
                return
            idx = sel[0]
            shape = self.roi_poly_shapes[idx]
            pts = shape.get("points", [])
            pts_str = "; ".join(f"{x},{y}" for x, y in pts)
            prompt = "Edit points as x,y; x,y; ..."
            new_pts = simpledialog.askstring("Edit Polyline ROI", prompt, initialvalue=pts_str, parent=self.root)
            if not new_pts:
                return
            points = self._parse_polyline_points(new_pts)
            feather = simpledialog.askinteger("Feather", "Feather (px):", initialvalue=int(shape.get("feather", 0)), parent=self.root, minvalue=0, maxvalue=256)
            self.roi_poly_shapes[idx] = {"points": points, "feather": int(feather or 0)}
            self._update_polyline_listbox()
            self._mark_dirty()
            self.status_label.configure(text=f"Polyline ROI updated ({len(points)} pts).")
        except ValueError as e:
            messagebox.showerror("Polyline", str(e))
        except Exception as e:
            self.status_label.configure(text=f"Polyline edit error: {e}")

    def remove_polyline_roi(self):
        try:
            sel = self.roi_poly_listbox.curselection()
            if not sel:
                self.status_label.configure(text="Select a polyline to remove.")
                return
            idx = sel[0]
            del self.roi_poly_shapes[idx]
            self._update_polyline_listbox()
            self._mark_dirty()
            self.status_label.configure(text="Polyline ROI removed.")
        except Exception as e:
            self.status_label.configure(text=f"Polyline remove error: {e}")

    def _on_roi_overlay_change(self, *_):
        try:
            opacity = float(self.roi_overlay_scale.get()) / 100.0
        except Exception:
            opacity = float(self.roi_preview_opacity.get())
        opacity = max(0.0, min(1.0, opacity))
        self.roi_preview_opacity.set(opacity)
        try:
            self.settings["roi_preview_opacity"] = opacity
            self.settings["roi_preview_enabled"] = bool(self.roi_preview_enabled.get())
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def _find_faces(self, frame_bgr, min_size=48):
        try:
            import cv2
        except Exception:
            return []
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        cascade_dir = getattr(cv2.data, "haarcascades", "")
        cascade_path = os.path.join(cascade_dir, "haarcascade_frontalface_default.xml") if cascade_dir else ""
        if not cascade_path or not os.path.exists(cascade_path):
            return []
        detector = cv2.CascadeClassifier(cascade_path)
        faces = detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(int(min_size), int(min_size)))
        return [(int(x), int(y), int(w), int(h)) for (x, y, w, h) in faces]

    def _find_persons(self, frame_bgr, scale=1.05, stride=8):
        try:
            import cv2
        except Exception:
            return []
        hog = cv2.HOGDescriptor()
        hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        h, w = frame_bgr.shape[:2]
        factor = 1.0
        frame_small = frame_bgr
        max_side = max(h, w)
        if max_side > 960:
            factor = max_side / 960.0
            new_w = max(64, int(w / factor))
            new_h = max(64, int(h / factor))
            frame_small = cv2.resize(frame_bgr, (new_w, new_h))
        rects, _ = hog.detectMultiScale(frame_small, winStride=(stride, stride), padding=(8, 8), scale=max(1.01, float(scale)))
        if factor != 1.0:
            rects = [(int(x * factor), int(y * factor), int(wd * factor), int(hh * factor)) for (x, y, wd, hh) in rects]
        return [(int(x), int(y), int(wd), int(hh)) for (x, y, wd, hh) in rects]

    def _detect_faces_for_frame(self, frame_bgr, frame_index, min_size):
        key = ("face", frame_index, int(min_size))
        if frame_index is not None and key in self._roi_detection_cache:
            return self._roi_detection_cache[key]
        rects = self._find_faces(frame_bgr, min_size)
        if frame_index is not None:
            self._roi_detection_cache[key] = rects
        return rects

    def _detect_persons_for_frame(self, frame_bgr, frame_index, scale, stride):
        key = ("person", frame_index, float(scale), int(stride))
        if frame_index is not None and key in self._roi_detection_cache:
            return self._roi_detection_cache[key]
        rects = self._find_persons(frame_bgr, scale=scale, stride=stride)
        if frame_index is not None:
            self._roi_detection_cache[key] = rects
        return rects

    def _mask_from_rectangles(self, rects, size, feather):
        try:
            import numpy as _np
            import cv2
        except Exception:
            return None
        h, w = size
        mask = _np.zeros((h, w), dtype=_np.uint8)
        for x, y, rw, rh in rects:
            x1 = max(0, min(w, x))
            y1 = max(0, min(h, y))
            x2 = max(0, min(w, x + rw))
            y2 = max(0, min(h, y + rh))
            if x2 > x1 and y2 > y1:
                mask[y1:y2, x1:x2] = 255
        if feather > 0:
            k = max(1, feather | 1)
            mask = cv2.GaussianBlur(mask, (k, k), 0)
        return mask.astype(_np.float32) / 255.0 if mask.max() > 0 else None

    def _polyline_mask(self, shapes, size):
        try:
            import numpy as _np
            import cv2
        except Exception:
            return None
        h, w = size
        if not shapes:
            return None
        mask = _np.zeros((h, w), dtype=_np.float32)
        for shape in shapes:
            pts = shape.get("points") or []
            if len(pts) < 3:
                continue
            arr = _np.array([pts], dtype=_np.int32)
            tmp = _np.zeros((h, w), dtype=_np.uint8)
            cv2.fillPoly(tmp, arr, 255)
            feather = int(shape.get("feather", 0) or 0)
            if feather > 0:
                k = max(1, feather | 1)
                tmp = cv2.GaussianBlur(tmp, (k, k), 0)
            mask = _np.maximum(mask, tmp.astype(_np.float32))
        if mask.max() <= 0:
            return None
        return _np.clip(mask / 255.0, 0.0, 1.0)

    def _apply_roi_overlay(self, frame_bgr, mask, opacity):
        if mask is None or opacity <= 0.0:
            return frame_bgr
        try:
            import numpy as _np
        except Exception:
            return frame_bgr
        mask = _np.clip(mask.astype(_np.float32), 0.0, 1.0)
        alpha = (mask * float(opacity))[:, :, None]
        base = frame_bgr.astype(_np.float32)
        overlay_color = _np.array([64.0, 128.0, 255.0], dtype=_np.float32)
        tinted = base * (1.0 - alpha) + overlay_color * alpha
        return tinted.clip(0, 255).astype(_np.uint8)

    def _get_roi_mask_for_frame(self, frame_bgr, roi_override=None, frame_index=None):
        try:
            import numpy as _np
            import cv2
        except Exception:
            return None
        h, w = frame_bgr.shape[:2]
        source_mode = (roi_override or {}).get('mode', self.roi_mode.get())
        if str(source_mode).lower() == 'smartcutout':
            if self.cutout_session is None:
                return _np.zeros((h, w), dtype=_np.float32)
            try:
                m = self.cutout_session.mask(int(frame_index))
                if self.mirror_enabled.get():
                    m = cv2.flip(m, 1)
                if self.flip_enabled.get():
                    m = cv2.flip(m, 0)
                if self.rotate_enabled.get():
                    m = cv2.rotate(m, cv2.ROTATE_90_CLOCKWISE)
                return cv2.resize(m, (w, h), interpolation=cv2.INTER_NEAREST).astype(_np.float32) / 255.
            except (ValueError, TypeError):
                return _np.zeros((h, w), dtype=_np.float32)
        data = roi_override if isinstance(roi_override, dict) else None
        mode_source = data.get("mode") if data and data.get("mode") is not None else (self.roi_mode.get() or "None")
        mode = str(mode_source or "None").lower()
        feather_default = int(self.roi_feather.get() or 0)
        feather = int((data.get("feather") if data else feather_default) or feather_default)
        polylines = None
        if data and data.get("polylines") is not None:
            polylines = [
                {
                    "points": [tuple(pt) for pt in (shape.get("points") or [])],
                    "feather": int(shape.get("feather", 0) or 0),
                }
                for shape in data.get("polylines")
            ]
        if polylines is None:
            polylines = [
                {
                    "points": [tuple(pt) for pt in (shape.get("points") or [])],
                    "feather": int(shape.get("feather", 0) or 0),
                }
                for shape in (self.roi_poly_shapes or [])
            ]
        mask = None
        if mode == "none":
            mask = None
        elif mode == "mask":
            if self._roi_mask_img is None and not (data and data.get("mask_path")):
                return None
            img = None
            try:
                if data and data.get("mask_path"):
                    img = Image.open(data['mask_path']).convert('L')
            except Exception:
                img = None
            src = img if img is not None else self._roi_mask_img
            if src is None:
                return None
            if self._roi_cache.get('size') == (w, h) and self._roi_cache.get('mask') is not None and img is None:
                m_img = self._roi_cache['mask']
            else:
                m_img = src.resize((w, h), Image.BILINEAR)
                if img is None:
                    self._roi_cache = {'size': (w, h), 'mask': m_img}
            mask = _np.array(m_img).astype(_np.float32) / 255.0
        elif mode == "videomask":
            if self._roi_mask_img is None:
                return None
            m_img = self._roi_mask_img.resize((w, h), Image.BILINEAR)
            mask = _np.array(m_img).astype(_np.float32) / 255.0
        elif mode == "rectangle":
            if data and data.get('rect') is not None:
                rect = data.get('rect') or {}
                x = int(rect.get('x', 0)); y = int(rect.get('y', 0)); rw = int(rect.get('w', 0)); rh = int(rect.get('h', 0))
                feather = int(data.get('feather', feather_default) or 0)
            else:
                x = int(self.roi_rect_x.get() or 0)
                y = int(self.roi_rect_y.get() or 0)
                rw = int(self.roi_rect_w.get() or 0)
                rh = int(self.roi_rect_h.get() or 0)
            if rw > 0 and rh > 0:
                m = _np.zeros((h, w), dtype=_np.uint8)
                x1 = max(0, min(w, x)); y1 = max(0, min(h, y))
                x2 = max(0, min(w, x + rw)); y2 = max(0, min(h, y + rh))
                if x2 > x1 and y2 > y1:
                    m[y1:y2, x1:x2] = 255
                if feather > 0:
                    k = max(1, feather | 1)
                    m = cv2.GaussianBlur(m, (k, k), 0)
                mask = m.astype(_np.float32) / 255.0
        elif mode == "colorkey":
            try:
                if data and data.get('colorkey') is not None:
                    ck = data.get('colorkey') or {}
                    r = int(ck.get('r', 0)); g = int(ck.get('g', 255)); b = int(ck.get('b', 0))
                    tol = int(ck.get('tol', 30)); inv = bool(ck.get('invert', False))
                    feather = int(data.get('feather', feather_default) or feather_default)
                else:
                    r = int(self.roi_ck_r.get() or 0); g = int(self.roi_ck_g.get() or 255); b = int(self.roi_ck_b.get() or 0)
                    tol = int(self.roi_ck_tol.get() or 30); inv = bool(self.roi_ck_invert.get())
                    feather = feather_default
            except Exception:
                r, g, b, tol, inv, feather = 0, 255, 0, 30, False, feather_default
            rgb = frame_bgr[..., ::-1].astype(_np.int16)
            target = _np.array([r, g, b], dtype=_np.int16)
            diff = _np.abs(rgb - target)
            dist = _np.max(diff, axis=2)
            mask = (dist <= tol).astype(_np.float32)
            if inv:
                mask = 1.0 - mask
            if feather > 0:
                k = max(1, feather | 1)
                mask = cv2.GaussianBlur(mask, (k, k), 0)
        elif mode == "polyline":
            mask = self._polyline_mask(polylines, (h, w))
        elif mode == "autoface":
            auto = data.get('auto') if data else {}
            face_min = int((auto.get('face_min') if auto else self.roi_face_min_size.get()) or 48)
            rects = self._detect_faces_for_frame(frame_bgr, frame_index, face_min)
            mask = self._mask_from_rectangles(rects, (h, w), feather)
        elif mode == "autoperson":
            auto = data.get('auto') if data else {}
            scale = float((auto.get('person_scale') if auto else self.roi_person_scale.get()) or 1.05)
            stride = int((auto.get('person_stride') if auto else self.roi_person_stride.get()) or 8)
            rects = self._detect_persons_for_frame(frame_bgr, frame_index, scale, stride)
            mask = self._mask_from_rectangles(rects, (h, w), feather)
        if polylines:
            poly_mask = self._polyline_mask(polylines, (h, w))
            if poly_mask is not None:
                mask = poly_mask if mask is None else _np.maximum(mask, poly_mask)
        if mask is not None:
            mask = _np.clip(mask, 0.0, 1.0)
        return mask

    def update_system_info(self):
        try:
            eng = self.engine_name.get(); vram = bool(self.use_vram.get())
            from app.diagnostics import system_summary
            self.sysinfo_label.configure(text=system_summary(eng, vram))
        except Exception:
            pass

    # --------- Presets ---------
    def save_params_preset(self):
        try:
            import json, datetime
            style = self.selected_style.get()
            params = self.collect_params()
            roi = self._collect_roi_settings()
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"{style.replace(' ','_')}_{ts}.json"
            path = filedialog.asksaveasfilename(title="Save Preset", defaultextension=".json", initialdir=self.presets_dir, initialfile=default_name,
                                                filetypes=[("JSON","*.json"),("All files","*.*")])
            if not path:
                return
            data = {"style": style, "engine": self.engine_name.get(), "params": params, "roi": roi}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            self.status_label.configure(text=f"Preset saved: {os.path.basename(path)}")
        except Exception as e:
            self._safe_messagebox_showerror("Save Preset", str(e))

    def load_params_preset(self):
        try:
            import json
            path = filedialog.askopenfilename(title="Load Preset", initialdir=self.presets_dir, filetypes=[("JSON","*.json"),("All files","*.*")])
            if not path:
                return
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            style = data.get("style")
            params = data.get("params", {})
            roi = data.get("roi")
            if style and style != self.selected_style.get():
                # switch style and rebuild
                self.selected_style.set(style)
                self.on_style_change()
            # set params
            for k, v in params.items():
                var = self.param_vars.get(k)
                if var is None:
                    continue
                try:
                    if isinstance(var, tk.IntVar):
                        var.set(int(v))
                    else:
                        var.set(float(v))
                except Exception:
                    pass
            # apply ROI if present
            if isinstance(roi, dict):
                self._apply_roi_settings(roi)
            self.apply_theme()
            self.status_label.configure(text=f"Preset loaded: {os.path.basename(path)}")
        except Exception as e:
            self._safe_messagebox_showerror("Load Preset", str(e))

    # --------- Open last output ---------
    def open_last_output(self):
        try:
            p = getattr(self, 'last_output_file', None)
            if not p or not os.path.exists(p):
                self.status_label.configure(text="No recent output file or file missing.")
                return
            if not open_path(p):
                self.status_label.configure(text="Cannot open output file.")
        except Exception as e:
            self.status_label.configure(text=f"Open file error: {e}")

    def on_engine_changed(self):
        name = self.engine_name.get()
        try:
            print(f"[GUI] Switching engine to {name}, use_vram={self.use_vram.get()}")
            self.engine = get_engine(name, use_vram=self.use_vram.get())
            self.settings["engine"] = name
            save_settings(self.settings)
            # refresh style options to match engine
            self.refresh_style_list()
            try:
                # If torch selected but not available, inform user (non-fatal)
                if name == "Torch" and getattr(self.engine, "_torch_error", None) is not None:
                    self.status_label.configure(text=f"Torch not available: {self.engine._torch_error}")
                    print(f"[GUI] Torch not available: {self.engine._torch_error}")
                else:
                    self.status_label.configure(text=f"Engine set to {name}")
                    print(f"[GUI] Engine set to {name}")
            except Exception:
                self.status_label.configure(text=f"Engine set to {name}")
        except Exception as e:
            self.status_label.configure(text=f"Engine error: {e}")
            print(f"[GUI] Engine error: {e}")

    def on_use_vram_toggled(self):
        try:
            if hasattr(self.engine, "set_use_vram"):
                self.engine.set_use_vram(bool(self.use_vram.get()))
            self.settings["use_vram"] = bool(self.use_vram.get())
            save_settings(self.settings)
            print(f"[GUI] use_vram toggled -> {self.use_vram.get()}")
        except Exception:
            pass

    def install_torchvision(self):
        try:
            import sys, subprocess
            self.status_label.configure(text="Installing torchvision...")
            cmd = [sys.executable, "-m", "pip", "install", "-U", "torchvision"]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if proc.returncode == 0:
                self.status_label.configure(text="torchvision installed.")
            else:
                self.status_label.configure(text="torchvision install failed (see console).")
                try:
                    print(proc.stdout.decode(errors='ignore'))
                    print(proc.stderr.decode(errors='ignore'))
                except Exception:
                    pass
        except Exception as e:
            self.status_label.configure(text=f"Install error: {e}")

    # ---------------- Helpers ----------------
    def _auto_version_path(self, path: str, is_dir: bool = False) -> str:
        try:
            base, ext = os.path.splitext(path) if not is_dir else (path, "")
            candidate = path
            n = 1
            while os.path.exists(candidate):
                suffix = f"_{n}"
                candidate = (base + suffix) if is_dir else (base + suffix + ext)
                n += 1
            return candidate
        except Exception:
            return path

    # ---------------- Batch queue handlers ----------------
    def batch_add_videos(self):
        paths = filedialog.askopenfilenames(title="Add videos to batch", filetypes=[("Video files","*.mp4;*.avi;*.mov;*.mkv"),("All files","*.*")])
        if not paths:
            return
        added = 0
        for p in paths:
            if p and p not in self.batch_items:
                self.batch_items.append(p)
                self.batch_listbox.insert("end", p)
                added += 1
        self.status_label.configure(text=f"Batch: added {added} file(s).")

    def batch_remove_selected(self):
        sel = list(self.batch_listbox.curselection())
        if not sel:
            return
        for idx in reversed(sel):
            try:
                p = self.batch_listbox.get(idx)
                self.batch_listbox.delete(idx)
                try:
                    self.batch_items.remove(p)
                except Exception:
                    pass
            except Exception:
                pass
        self.status_label.configure(text="Batch: removed selected.")

    def batch_clear(self):
        try:
            self.batch_listbox.delete(0, "end")
            self.batch_items = []
        except Exception:
            pass
        self.status_label.configure(text="Batch: cleared.")

    def batch_choose_preset(self):
        path = filedialog.askopenfilename(title="Choose Preset (JSON)", filetypes=[("JSON","*.json"),("All files","*.*")])
        if not path:
            return
        self.batch_preset_path.set(path)
        self.batch_preset_label.configure(text=os.path.basename(path))
        self.status_label.configure(text=f"Batch preset: {os.path.basename(path)}")

    def start_batch_thread(self):
        if self.export_format.get() == "Transparent PNG (original)":
            messagebox.showinfo("Transparent export", "Export each source with its own saved and tracked selection.")
            return
        if not self.batch_items:
            messagebox.showwarning("Batch", "No videos in batch queue.")
            return
        # mark batch start time for ETA
        try:
            self._batch_start_time = time.time()
        except Exception:
            self._batch_start_time = None
        t = threading.Thread(target=self._batch_worker, daemon=True)
        t.start()

    def _batch_worker(self):
        import json
        total = len(self.batch_items)
        preset_data = None
        # Load preset if given
        try:
            p = self.batch_preset_path.get()
            if p:
                with open(p, "r", encoding="utf-8") as f:
                    preset_data = json.load(f)
        except Exception as e:
            self.ui_queue.put({ _STATUS: f"Preset load failed: {e}" })
            preset_data = None

        # Optionally switch engine to preset engine
        if preset_data and bool(self.batch_use_preset_engine.get()):
            eng = preset_data.get("engine")
            if eng in ("OpenCV","Torch"):
                try:
                    self.engine_name.set(eng)
                    self.on_engine_changed()
                except Exception:
                    pass

        for idx, video in enumerate(list(self.batch_items)):
            if getattr(self, "_stop_requested", False):
                break
            try:
                # Apply preset style+params before each item
                if preset_data:
                    style = preset_data.get("style")
                    if style:
                        self.selected_style.set(style)
                        self.on_style_change()
                    params = preset_data.get("params", {})
                    for k, v in params.items():
                        var = self.param_vars.get(k)
                        if var is not None:
                            try:
                                if isinstance(var, tk.IntVar):
                                    var.set(int(v))
                                else:
                                    var.set(float(v))
                            except Exception:
                                pass
                    self.apply_theme()

                self.ui_queue.put({ _STATUS: f"Batch {idx+1}/{total}: {os.path.basename(video)}" })
                ok, out_path = self._convert_video(video, batch_idx=idx, batch_total=total)
                if ok:
                    self.last_output_file = out_path
                    self.ui_queue.put({ _STATUS: f"Saved: {out_path}" })
                else:
                    self.ui_queue.put({ _STATUS: f"Failed: {video}" })
            except Exception as e:
                self.ui_queue.put({ _STATUS: f"Error: {e}" })

        self.ui_queue.put({ _STATUS: "Batch done." })

    def _convert_video(self, video, batch_idx=None, batch_total=None):
        # Returns (ok, out_path_or_none). Similar to _convert_worker, but for batch.
        import cv2
        try:
            # reset temporal state for conversion run
            try:
                from filters import reset_temporal
                reset_temporal()
            except Exception:
                pass
            try:
                if hasattr(self.engine, 'reset_temporal'):
                    self.engine.reset_temporal()
            except Exception:
                pass

            props = read_video_properties(video)
            total_frames = props["frame_count"]
            fps = props["fps"]
            w = props["width"]
            h = props["height"]

            base, ext = os.path.splitext(video)
            try:
                raw_style = self.selected_style.get()
            except Exception:
                raw_style = "style"
            safe_style = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw_style))
            # export format
            fmt = (self.export_format.get() if hasattr(self, 'export_format') else "MP4 (H.264)")
            out_base_noext = f"{os.path.splitext(os.path.basename(video))[0]}_{safe_style}"
            if self.output_dir and os.path.isdir(self.output_dir):
                base_path = os.path.join(self.output_dir, out_base_noext)
            else:
                base_path = f"{base}_{safe_style}"
            use_png_frames = (fmt == "PNG Frames")
            use_gif = (fmt == "GIF")
            if use_png_frames:
                out_name = self._auto_version_path(base_path + "_frames", is_dir=True)
                try:
                    os.makedirs(out_name, exist_ok=True)
                except Exception:
                    pass
            elif use_gif:
                out_name = self._auto_version_path(base_path + ".gif")
            else:
                ext_out = ".avi" if fmt == "AVI (MJPG)" else ".mp4"
                out_name = self._auto_version_path(base_path + ext_out)

            # Writer selection (reuse same logic)
            use_imageio = False
            writer_io = None
            is_torch = False
            try:
                is_torch = (self.engine_name.get() == "Torch")
            except Exception:
                is_torch = False
            if use_gif:
                try:
                    import imageio
                    writer_io = imageio.get_writer(out_name, mode='I', duration=(1.0/float(fps or 10.0)))
                    use_imageio = True
                    out = None
                except Exception:
                    writer_io = None
                    use_imageio = False
                    out = None
            elif is_torch and (not use_png_frames) and fmt == "MP4 (H.264)":
                try:
                    import imageio
                    writer_io = imageio.get_writer(out_name, fps=(fps or 25.0), codec='libx264')
                    use_imageio = True
                    out = None
                except Exception:
                    writer_io = None
                    use_imageio = False
                    out = None
            if not use_imageio and not use_png_frames and not use_gif:
                if fmt == "AVI (MJPG)":
                    fourcc = cv2.VideoWriter_fourcc(*'MJPG')
                    out = cv2.VideoWriter(out_name, fourcc, fps or 25.0, (w, h))
                else:
                    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                    out = cv2.VideoWriter(out_name, fourcc, fps or 25.0, (w, h))
                if not out or not out.isOpened():
                    try:
                        if fmt == "AVI (MJPG)":
                            fourcc2 = cv2.VideoWriter_fourcc(*'MJPG')
                        else:
                            fourcc2 = cv2.VideoWriter_fourcc(*'avc1')
                        out = cv2.VideoWriter(out_name, fourcc2, fps or 25.0, (w, h))
                    except Exception:
                        out = None
                if (not out or not out.isOpened()) and not use_imageio and fmt == "MP4 (H.264)":
                    try:
                        import imageio
                        writer_io = imageio.get_writer(out_name, fps=(fps or 25.0), codec='libx264')
                        use_imageio = True
                        out = None
                    except Exception:
                        writer_io = None
                        use_imageio = False
                        out = None

            cap = cv2.VideoCapture(video)
            if not cap.isOpened():
                return False, None
            start_time = time.time()
            frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or total_frames or 0)
            reverse_mode = bool(self.reverse_enabled.get()) and frame_count > 0

            if reverse_mode and frame_count > 0:
                indices = list(range(frame_count - 1, -1, -1))
                processed_count = 0
                total_iters = len(indices)
                for cur_idx in indices:
                    if getattr(self, "_stop_requested", False):
                        break
                    _seek_frame(cur_idx)
                    ret, frame = cap.read()
                    if not ret:
                        continue
                    try:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                        if bool(self.rotate_enabled.get()):
                            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                    except Exception:
                        pass
                    cur_pos = int(cur_idx)
                    params = self.get_params_for_frame(cur_pos)
                    try:
                        t0 = time.time()
                        style_use = self.get_style_for_frame(cur_pos)
                        processed = self.engine.process_frame(frame, style_use, self.overlays, self.templates, params=params, preview=False)
                        t1 = time.time()
                    except Exception:
                        processed = frame
                        t1 = t0 = time.time()
                    try:
                        roi_data = self.get_roi_for_frame(cur_pos)
                        mask = self._get_roi_mask_for_frame(processed, roi_override=roi_data, frame_index=cur_pos)
                        if mask is not None:
                            import numpy as _np
                            m3 = _np.dstack([mask, mask, mask])
                            processed = (processed.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                    except Exception:
                        pass
                    try:
                        import numpy as _np
                        if processed is None:
                            processed = frame
                        if processed.dtype != _np.uint8:
                            try:
                                processed = _np.nan_to_num(processed, nan=0.0, posinf=255.0, neginf=0.0)
                            except Exception:
                                pass
                            processed = _np.clip(processed, 0, 255).astype(_np.uint8)
                        if processed.ndim == 2 or (processed.ndim == 3 and processed.shape[2] == 1):
                            processed = cv2.cvtColor(processed, cv2.COLOR_GRAY2BGR)
                        if processed.ndim == 3 and processed.shape[2] > 3:
                            processed = processed[:, :, :3]
                        if processed.shape[:2] != (h, w):
                            processed = cv2.resize(processed, (w, h), interpolation=cv2.INTER_LINEAR)
                    except Exception:
                        pass
                    if use_png_frames:
                        try:
                            import imageio.v3 as iio
                            pos = cur_pos + 1
                            fname = f"{out_base_noext}__frame{pos}.png"
                            fpath = os.path.join(out_name, fname)
                            iio.imwrite(fpath, processed[..., ::-1])
                        except Exception:
                            pass
                    elif use_gif and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    elif use_imageio and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    else:
                        try:
                            out.write(processed)
                        except Exception:
                            pass
                    processed_count += 1
                    progress = processed_count / max(1, total_iters) * 100
                    elapsed = time.time() - start_time
                    remaining = elapsed / max(1, processed_count) * (total_iters - processed_count) if processed_count else 0
                    self.ui_queue.put({ _PROGRESS: progress, _ETA: human_seconds(int(remaining)), _STATUS: f"Rendering frame {cur_pos+1}/{total_frames}" })
                    try:
                        if bool(self.bench_enabled.get()):
                            dt = (t1 - t0) * 1000.0
                            self.ui_queue.put({'bench': {'ms': f"{dt:.1f}", 'avg': '--', 'fps': '--'}})
                    except Exception:
                        pass
            else:
                frames_to_process = int(total_frames)
                for i in range(frames_to_process):
                    if getattr(self, "_stop_requested", False):
                        break
                    ret, frame = cap.read()
                    if not ret:
                        break
                    # Mirror/flip/rotate
                    try:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                        if bool(self.rotate_enabled.get()):
                            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
                    except Exception:
                        pass
    
                    # params + keyframes at this frame
                    try:
                        cur_pos = start_idx + i
                    except Exception:
                        cur_pos = i
                    params = self.get_params_for_frame(cur_pos)
                    try:
                        style_use = self.get_style_for_frame(cur_pos)
                        processed = self.engine.process_frame(frame, style_use, self.overlays, self.templates, params=params, preview=False)
                    except Exception:
                        processed = frame
    
                # ROI composite
                try:
                    roi_data = self.get_roi_for_frame(cur_pos)
                    mask = self._get_roi_mask_for_frame(processed, roi_override=roi_data, frame_index=cur_pos)
                    if mask is not None:
                        import numpy as _np
                        m3 = _np.dstack([mask, mask, mask])
                        processed = (processed.astype(_np.float32) * m3 + frame.astype(_np.float32) * (1.0 - m3)).clip(0,255).astype(_np.uint8)
                except Exception:
                    pass
    
                    # Sanitize for writer
                    try:
                        import numpy as _np
                        if processed is None:
                            processed = frame
                        if processed.dtype != _np.uint8:
                            try:
                                processed = _np.nan_to_num(processed, nan=0.0, posinf=255.0, neginf=0.0)
                            except Exception:
                                pass
                            processed = _np.clip(processed, 0, 255).astype(_np.uint8)
                        if processed.ndim == 2 or (processed.ndim == 3 and processed.shape[2] == 1):
                            processed = cv2.cvtColor(processed, cv2.COLOR_GRAY2BGR)
                        if processed.ndim == 3 and processed.shape[2] > 3:
                            processed = processed[:, :, :3]
                        if processed.shape[:2] != (h, w):
                            processed = cv2.resize(processed, (w, h), interpolation=cv2.INTER_LINEAR)
                    except Exception:
                        pass
    
                    if use_png_frames:
                        try:
                            import imageio.v3 as iio
                            pos = i + 1
                            fname = f"{out_base_noext}__frame{pos}.png"
                            fpath = os.path.join(out_name, fname)
                            iio.imwrite(fpath, processed[..., ::-1])
                        except Exception:
                            pass
                    elif use_gif and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    elif use_imageio and writer_io is not None:
                        try:
                            writer_io.append_data(processed[..., ::-1])
                        except Exception:
                            pass
                    else:
                        try:
                            out.write(processed)
                        except Exception:
                            pass
    
                    # overall batch progress update + ETA
                    try:
                        if batch_idx is not None and batch_total:
                            frac = (i+1) / max(1, frames_to_process)
                            overall = (batch_idx + frac) / float(batch_total) * 100.0
                            # ETA from batch start time and overall percent
                            eta_txt = "--"
                            try:
                                if hasattr(self, '_batch_start_time') and self._batch_start_time:
                                    elapsed = time.time() - float(self._batch_start_time)
                                    p = max(1e-6, overall/100.0)
                                    remaining = elapsed * (1.0/p - 1.0)
                                    eta_txt = human_seconds(int(remaining))
                            except Exception:
                                pass
                            self.ui_queue.put({ _PROGRESS: overall, _ETA: eta_txt })
                    except Exception:
                        pass
    
            # Close
            try:
                cap.release()
            except Exception:
                pass
            if not use_png_frames:
                try:
                    if use_imageio and writer_io is not None:
                        writer_io.close()
                    elif out is not None:
                        out.release()
                except Exception:
                    pass

            # Optional mux audio
            try:
                if (fmt == "MP4 (H.264)") and not getattr(self, "_stop_requested", False) and bool(self.mux_audio.get()):
                    muxed = self._mux_audio(out_name, video, reverse_audio=reverse_mode)
                    if muxed and os.path.exists(muxed):
                        try:
                            os.replace(muxed, out_name)
                        except Exception:
                            pass
            except Exception:
                pass
            return True, out_name
        except Exception:
            return False, None
    def _mux_audio(self, rendered_path, source_path, reverse_audio=False):
        """Mux audio from the source video and optional music track into rendered_path."""
        try:
            import shutil, subprocess, os
            ff = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
            if not ff:
                self.ui_queue.put({ _STATUS: "FFmpeg not found; skipping audio mux." })
                return None
            out_dir = os.path.dirname(rendered_path) or os.getcwd()
            base = os.path.splitext(os.path.basename(rendered_path))[0]
            tmp_out = os.path.join(out_dir, f"{base}_mux_tmp.mp4")
            try:
                volume = float(self.audio_volume.get())
            except Exception:
                volume = 1.0
            volume = max(0.0, min(2.0, volume))
            try:
                music_path = (self.music_path.get() or "").strip()
            except Exception:
                music_path = ""
            has_music = bool(music_path and os.path.exists(music_path))
            try:
                music_vol = float(self.music_volume.get())
            except Exception:
                music_vol = 0.6
            music_vol = max(0.0, min(2.0, music_vol))
            try:
                music_offset = float(self.music_offset.get())
            except Exception:
                music_offset = 0.0
            use_orig = volume > 0.0
            cmd = [ff, "-y", "-i", rendered_path]
            next_stream_index = 1
            orig_stream = None
            music_stream = None
            if use_orig:
                cmd += ["-i", source_path]
                orig_stream = f"{next_stream_index}:a"
                next_stream_index += 1
            if has_music:
                cmd += ["-i", music_path]
                music_stream = f"{next_stream_index}:a"
                next_stream_index += 1
            filter_steps = []
            mix_labels = []
            if use_orig:
                label = "origv"
                chain = f"[{orig_stream}]"
                if reverse_audio:
                    filter_steps.append(f"{chain}areverse[origrev]")
                    chain = "[origrev]"
                if abs(volume - 1.0) < 0.01 and not has_music and not reverse_audio:
                    filter_steps.append(f"{chain}anull[{label}]")
                else:
                    filter_steps.append(f"{chain}volume={volume:.2f}[{label}]")
                mix_labels.append(label)
            if has_music:
                label = "musv"
                chain = f"[{music_stream}]"
                if music_offset > 0.0:
                    delay_ms = int(music_offset * 1000)
                    filter_steps.append(f"{chain}adelay={delay_ms}|{delay_ms}[musd]")
                    chain = "[musd]"
                elif music_offset < 0.0:
                    start_time = max(0.0, -music_offset)
                    filter_steps.append(f"{chain}atrim=start={start_time}[must]")
                    chain = "[must]"
                filter_steps.append(f"{chain}volume={music_vol:.2f}[{label}]")
                mix_labels.append(label)
            final_audio_label = None
            if len(mix_labels) == 0:
                final_audio_label = None
            elif len(mix_labels) == 1:
                final_audio_label = mix_labels[0]
            else:
                mix_expr = ''.join(f"[{lbl}]" for lbl in mix_labels)
                filter_steps.append(f"{mix_expr}amix=inputs={len(mix_labels)}:dropout_transition=0[aout]")
                final_audio_label = "aout"
            cmd += ["-map", "0:v:0"]
            if final_audio_label is None:
                cmd += ["-an", "-c:v", "copy", "-movflags", "+faststart", tmp_out]
            else:
                if filter_steps:
                    cmd += ["-filter_complex", ';'.join(filter_steps)]
                    audio_map = f"[{final_audio_label}]"
                else:
                    audio_map = f"[{orig_stream}]"
                cmd += ["-map", audio_map, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", tmp_out]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if proc.returncode == 0 and os.path.exists(tmp_out):
                suffix = " (reversed)" if reverse_audio and use_orig else ""
                if final_audio_label is None:
                    msg = "Audio removed (muted output)."
                elif has_music and use_orig:
                    msg = f"Audio mix (orig {int(round(volume*100))}%, music {int(round(music_vol*100))}%)."
                elif has_music:
                    msg = f"Music track muxed at {int(round(music_vol*100))}% volume."
                elif use_orig and abs(volume - 1.0) < 0.01:
                    msg = "Audio muxed with FFmpeg."
                else:
                    msg = f"Audio muxed at {int(round(volume*100))}% volume."
                if suffix and msg.endswith('.'):
                    msg = msg[:-1] + suffix + '.'
                else:
                    msg += suffix
                self.ui_queue.put({ _STATUS: msg })
                return tmp_out
            else:
                self.ui_queue.put({ _STATUS: "Audio mux skipped (FFmpeg error or no audio)." })
                try:
                    if os.path.exists(tmp_out):
                        os.remove(tmp_out)
                except Exception:
                    pass
                return None
        except Exception:
            return None

    def _collect_project_state(self):
        state = {}
        try:
            state['video_path'] = self.video_path
        except Exception:
            state['video_path'] = None
        try:
            state['style'] = self.selected_style.get()
        except Exception:
            state['style'] = None
        try:
            state['export_basename'] = self.export_basename.get()
        except Exception:
            state['export_basename'] = ""
        try:
            state['engine'] = self.engine_name.get()
        except Exception:
            state['engine'] = None
        try:
            state['use_vram'] = bool(self.use_vram.get())
        except Exception:
            state['use_vram'] = False
        try:
            state['reverse'] = bool(self.reverse_enabled.get())
        except Exception:
            state['reverse'] = False
        try:
            params_state = {k: v.get() for k, v in (self.param_vars or {}).items()}
        except Exception:
            params_state = {}
        state['params'] = params_state
        try:
            roi_state = self._collect_roi_settings()
        except Exception:
            roi_state = {}
        state['roi'] = roi_state
        try:
            state['keyframes'] = list(self.keyframes or [])
        except Exception:
            state['keyframes'] = []
        try:
            state['overlays'] = list(self.overlays or [])
        except Exception:
            state['overlays'] = []
        try:
            state['templates'] = list(self.templates or [])
        except Exception:
            state['templates'] = []
        try:
            state['batch'] = {
                'items': list(self.batch_items or []),
                'preset_path': self.batch_preset_path.get(),
                'use_preset_engine': bool(self.batch_use_preset_engine.get()),
            }
        except Exception:
            state['batch'] = {'items': [], 'preset_path': '', 'use_preset_engine': False}
        try:
            state['audio'] = {
                'mux': bool(self.mux_audio.get()),
                'volume': float(self.audio_volume.get()),
                'music_path': (self.music_path.get() or ''),
                'music_volume': float(self.music_volume.get()),
                'music_offset': float(self.music_offset.get()),
            }
        except Exception:
            state['audio'] = {'mux': False, 'volume': 1.0, 'music_path': '', 'music_volume': 0.6, 'music_offset': 0.0}
        try:
            state['preview'] = {
                'fps': int(self.preview_fps.get()),
                'scale': int(self.preview_scale.get()),
            }
        except Exception:
            state['preview'] = {'fps': 12, 'scale': 100}
        state['smart_cutout'] = self.cutout_session.state() if self.cutout_session else None
        state['project_version'] = 2
        return state

    def _apply_project_state(self, data):
        if getattr(self, "_cutout_export_busy", False):
            raise ValueError("Stop or finish the current export before loading a project")
        try:
            video_path = data.get('video_path')
            if video_path and os.path.exists(video_path):
                self._load_video_path(video_path)
        except Exception:
            pass
        if self.cutout_session:
            self.cutout_session.close()
            self.cutout_session = None
        if data.get('smart_cutout') and self.video_path:
            try:
                self.cutout_session = CutoutSession(self.video_path, data['smart_cutout'])
            except Exception as exc:
                self.roi_mode.set('None')
                self.status_label.configure(text=f'Saved cutout rejected: {exc}')
        try:
            style = data.get('style')
            if style and style in AVAILABLE_STYLES:
                self.selected_style.set(style)
                self.on_style_change()
        except Exception:
            pass
        try:
            base_hint = data.get('export_basename')
            if base_hint is not None:
                self.export_basename.set(base_hint)
        except Exception:
            pass
        params_state = data.get('params') or {}
        try:
            for key, value in params_state.items():
                var = self.param_vars.get(key)
                if var is None:
                    continue
                try:
                    var.set(value)
                except Exception:
                    pass
        except Exception:
            pass
        roi_state = data.get('roi') or {}
        try:
            mode = roi_state.get('mode', self.roi_mode.get())
            if mode:
                self.roi_mode.set(mode)
        except Exception:
            pass
        try:
            rect = roi_state.get('rect') or {}
            self.roi_rect_x.set(int(rect.get('x', self.roi_rect_x.get())))
            self.roi_rect_y.set(int(rect.get('y', self.roi_rect_y.get())))
            self.roi_rect_w.set(int(rect.get('w', self.roi_rect_w.get())))
            self.roi_rect_h.set(int(rect.get('h', self.roi_rect_h.get())))
        except Exception:
            pass
        try:
            self.roi_feather.set(int(roi_state.get('feather', self.roi_feather.get())))
        except Exception:
            pass
        try:
            ck = roi_state.get('colorkey') or {}
            self.roi_ck_r.set(int(ck.get('r', self.roi_ck_r.get())))
            self.roi_ck_g.set(int(ck.get('g', self.roi_ck_g.get())))
            self.roi_ck_b.set(int(ck.get('b', self.roi_ck_b.get())))
            self.roi_ck_tol.set(int(ck.get('tol', self.roi_ck_tol.get())))
            self.roi_ck_invert.set(bool(ck.get('invert', self.roi_ck_invert.get())))
        except Exception:
            pass
        try:
            preview_cfg = roi_state.get('preview') or {}
            self.roi_preview_enabled.set(bool(preview_cfg.get('enabled', self.roi_preview_enabled.get())))
            opacity = float(preview_cfg.get('opacity', self.roi_preview_opacity.get()))
            self.roi_preview_opacity.set(max(0.0, min(1.0, opacity)))
            self.roi_overlay_scale.set(int(round(self.roi_preview_opacity.get() * 100)))
        except Exception:
            pass
        try:
            auto_cfg = roi_state.get('auto') or {}
            self.roi_face_min_size.set(int(auto_cfg.get('face_min', self.roi_face_min_size.get())))
            self.roi_person_scale.set(float(auto_cfg.get('person_scale', self.roi_person_scale.get())))
            self.roi_person_stride.set(int(auto_cfg.get('person_stride', self.roi_person_stride.get())))
        except Exception:
            pass
        try:
            self.roi_poly_shapes = list(roi_state.get('polylines') or [])
        except Exception:
            self.roi_poly_shapes = []
        try:
            self.keyframes = list(data.get('keyframes') or [])
            self.update_kf_list()
        except Exception:
            pass
        try:
            self.overlays = list(data.get('overlays') or [])
            self.overlay_listbox.delete(0, 'end')
            for item in self.overlays:
                self.overlay_listbox.insert('end', os.path.basename(item))
        except Exception:
            pass
        try:
            self.templates = list(data.get('templates') or [])
            self.template_listbox.delete(0, 'end')
            for item in self.templates:
                self.template_listbox.insert('end', os.path.basename(item))
        except Exception:
            pass
        batch_state = data.get('batch') or {}
        try:
            self.batch_items = list(batch_state.get('items') or [])
            self.batch_listbox.delete(0, 'end')
            for item in self.batch_items:
                self.batch_listbox.insert('end', item)
            self.batch_preset_path.set(batch_state.get('preset_path', ''))
            self.batch_use_preset_engine.set(bool(batch_state.get('use_preset_engine', False)))
        except Exception:
            pass
        audio_state = data.get('audio') or {}
        try:
            self.mux_audio.set(bool(audio_state.get('mux', self.mux_audio.get())))
        except Exception:
            pass
        try:
            vol = float(audio_state.get('volume', self.audio_volume.get()))
            self.audio_volume_percent.set(max(0.0, min(200.0, vol * 100.0)))
            self._on_audio_volume_change()
        except Exception:
            pass
        try:
            self.music_path.set(audio_state.get('music_path', ''))
        except Exception:
            self.music_path = tk.StringVar(value=audio_state.get('music_path', ''))
        self._update_music_label()
        try:
            self.music_volume_percent.set(max(0.0, min(200.0, float(audio_state.get('music_volume', self.music_volume.get())) * 100.0)))
            self._on_music_volume_change()
        except Exception:
            pass
        try:
            self.music_offset.set(float(audio_state.get('music_offset', self.music_offset.get())))
            self._on_music_offset_change()
        except Exception:
            pass
        preview_state = data.get('preview') or {}
        try:
            self.preview_fps.set(int(preview_state.get('fps', self.preview_fps.get())))
            self._on_preview_fps_change()
        except Exception:
            pass
        try:
            self.preview_scale.set(int(preview_state.get('scale', self.preview_scale.get())))
            self.preview_scale_slider.set(self.preview_scale.get())
            self._on_preview_scale_change()
        except Exception:
            pass
        self._roi_detection_cache = {}
        self._update_polyline_listbox()
        self._update_clipboard_buttons()
        self.project_dirty = False
        try:
            rev = data.get('reverse')
            if rev is not None:
                self.reverse_enabled.set(bool(rev))
                try:
                    self.reverse_btn.configure(text=("Reverse: ON" if bool(rev) else "Reverse: OFF"))
                except Exception:
                    pass
        except Exception:
            pass


    def new_project(self):
        if getattr(self, "_cutout_export_busy", False):
            messagebox.showinfo("Export running", "Stop or finish the current export first.")
            return
        try:
            if getattr(self, "project_dirty", False):
                proceed = messagebox.askyesno("New Project", "You have unsaved changes. Start a new project anyway?")
                if not proceed:
                    return
        except Exception:
            pass
        self.clear_project(confirm=False)
        default_name = ""
        try:
            if self.video_path:
                default_name = os.path.splitext(os.path.basename(self.video_path))[0]
        except Exception:
            default_name = ""
        path = filedialog.asksaveasfilename(
            title="Create New Project",
            defaultextension=".json",
            initialdir=self.last_project_dir or os.getcwd(),
            initialfile=(default_name or "project"),
            filetypes=[("Project", "*.json"), ("All files", "*.*")]
        )
        if not path:
            self.project_dirty = False
            self.status_label.configure(text="New blank project ready.")
            self.current_project_path = None
            return
        try:
            self._save_project_to_path(path)
            self.status_label.configure(text=f"New project created: {os.path.basename(path)}")
        except Exception as e:
            self.status_label.configure(text=f"New project error: {e}")

    def clear_project(self, confirm=True):
        if getattr(self, "_cutout_export_busy", False):
            messagebox.showinfo("Export running", "Stop or finish the current export first.")
            return
        if confirm:
            try:
                if not messagebox.askyesno("Clear Project", "Are you sure you want to clear the current project?"):
                    return
            except Exception:
                pass
        empty_state = {
            "video_path": None,
            "style": AVAILABLE_STYLES[0] if AVAILABLE_STYLES else None,
            "engine": "OpenCV",
            "use_vram": False,
            "reverse": False,
            "params": {},
            "roi": {
                "mode": "None",
                "rect": {"x": 0, "y": 0, "w": 0, "h": 0},
                "feather": 0,
                "colorkey": {"r": 0, "g": 255, "b": 0, "tol": 30, "invert": False},
                "polylines": [],
                "preview": {"enabled": False, "opacity": float(self.roi_preview_opacity.get() if hasattr(self, 'roi_preview_opacity') else 0.35)},
                "auto": {"face_min": 48, "person_scale": 1.05, "person_stride": 8},
            },
            "keyframes": [],
            "overlays": [],
            "templates": [],
            "batch": {'items': [], 'preset_path': '', 'use_preset_engine': False},
            "audio": {'mux': False, 'volume': 1.0, 'music_path': '', 'music_volume': 0.6, 'music_offset': 0.0},
            "preview": {'fps': 12, 'scale': 100},
        }
        try:
            self._apply_project_state(empty_state)
        except Exception:
            pass
        self.video_path = None
        try:
            self.vid_label.configure(text="No file loaded")
        except Exception:
            pass
        self.total_frames = 0
        try:
            self.scrub_scale.configure(to=0)
            self.scrub_var.set(0)
            self._update_scrub_percent(0)
            self.draw_kf_ticks()
        except Exception:
            pass
        self.keyframes = []
        self.keyframe_clipboard = None
        self.update_kf_list()
        self._update_clipboard_buttons()
        self.overlays = []
        self.templates = []
        self.batch_items = []
        self.current_project_path = None
        self.project_dirty = False
        try:
            self.export_basename.set("")
        except Exception:
            pass
        try:
            self._show_preview_placeholder()
        except Exception:
            pass
        self.status_label.configure(text="Project cleared.")

    def _save_project_to_path(self, path):
        import json
        state = self._collect_project_state()
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(state, f, indent=2)
        self.last_project_dir = os.path.dirname(path)
        try:
            self.settings["last_project_dir"] = self.last_project_dir
            save_settings(self.settings)
        except Exception:
            pass
        self.project_dirty = False
        self.current_project_path = path
        try:
            if not (self.export_basename.get() or "").strip():
                self.export_basename.set(os.path.splitext(os.path.basename(path))[0])
        except Exception:
            pass
        add_recent_kind("projects", path)
        self.refresh_recent_projects()

    def _load_project_from_path(self, path):
        import json
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        self._apply_project_state(data)
        self.last_project_dir = os.path.dirname(path)
        try:
            self.settings["last_project_dir"] = self.last_project_dir
            save_settings(self.settings)
        except Exception:
            pass
        self.project_dirty = False
        self.current_project_path = path
        add_recent_kind("projects", path)
        self.refresh_recent_projects()
        self._update_clipboard_buttons()

    def refresh_recent_projects(self):
        try:
            self.recent_projects = load_recent_kind("projects")
        except Exception:
            self.recent_projects = []
        try:
            if hasattr(self, "recent_projects_list"):
                self.recent_projects_list.delete(0, "end")
                for item in self.recent_projects:
                    if not item:
                        display = "(empty)"
                    else:
                        base = os.path.basename(item)
                        directory = os.path.dirname(item)
                        missing = not os.path.exists(item)
                        display = f"{base} — {directory}" if directory else base
                        if missing:
                            display += " (missing)"
                    self.recent_projects_list.insert("end", display)
        except Exception:
            pass

    def load_project_from_recent(self):
        try:
            sel = self.recent_projects_list.curselection()
        except Exception:
            sel = ()
        if not sel:
            return
        idx = sel[0]
        try:
            path = self.recent_projects[idx]
        except Exception:
            return
        if not path or not os.path.exists(path):
            try:
                remove = messagebox.askyesno("Missing Project", "Project file not found. Remove it from recents?")
            except Exception:
                remove = True
            if remove:
                self.remove_recent_project(index=idx)
            return
        try:
            self._load_project_from_path(path)
            self.status_label.configure(text=f"Project loaded: {os.path.basename(path)}")
        except Exception as e:
            self.status_label.configure(text=f"Project load error: {e}")

    def remove_recent_project(self, index=None):
        try:
            if index is None:
                sel = self.recent_projects_list.curselection()
                if not sel:
                    return
                index = sel[0]
            if not hasattr(self, "recent_projects"):
                self.recent_projects = load_recent_kind("projects")
            if 0 <= index < len(self.recent_projects):
                del self.recent_projects[index]
                save_recent_kind("projects", self.recent_projects)
        except Exception:
            pass
        self.refresh_recent_projects()
        self.status_label.configure(text="Updated recent projects.")

    def save_project(self):
        path = filedialog.asksaveasfilename(title="Save Project", defaultextension=".json", initialdir=self.last_project_dir or os.getcwd(), filetypes=[("Project", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            self._save_project_to_path(path)
            self.status_label.configure(text=f"Project saved: {os.path.basename(path)}")
        except Exception as e:
            self.status_label.configure(text=f"Project save error: {e}")

    def load_project(self):
        path = filedialog.askopenfilename(title="Load Project", initialdir=self.last_project_dir or os.getcwd(), filetypes=[("Project", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            self._load_project_from_path(path)
            self.status_label.configure(text=f"Project loaded: {os.path.basename(path)}")
        except Exception as e:
            self.status_label.configure(text=f"Project load error: {e}")

    def _autosave_project(self):
        try:
            import json
            state = self._collect_project_state()
            with open(self.autosave_path, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except Exception:
            pass
        finally:
            self._autosave_after_id = None

    def _restore_autosave_if_available(self):
        try:
            if self.autosave_path and os.path.exists(self.autosave_path):
                import json
                with open(self.autosave_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self._apply_project_state(data)
                    self.status_label.configure(text="Autosave restored.")
        except Exception:
            pass
    def _on_mux_audio_toggled(self):
        try:
            self.settings["mux_audio"] = bool(self.mux_audio.get())
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def _on_audio_volume_change(self, *_):
        try:
            val_percent = float(self.audio_volume_percent.get())
        except Exception:
            val_percent = float(self.audio_volume.get() * 100.0)
        val_percent = max(0.0, min(200.0, val_percent))
        val = val_percent / 100.0
        try:
            self.audio_volume.set(val)
        except Exception:
            pass
        try:
            self.audio_volume_label.configure(text=f"{int(round(val * 100))}%")
        except Exception:
            pass
        try:
            self.settings["audio_volume"] = val
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def _on_music_volume_change(self, *_):
        try:
            val_percent = float(self.music_volume_percent.get())
        except Exception:
            val_percent = float(self.music_volume.get() * 100.0)
        val_percent = max(0.0, min(200.0, val_percent))
        val = val_percent / 100.0
        try:
            self.music_volume.set(val)
        except Exception:
            pass
        try:
            self.music_volume_label.configure(text=f"{int(round(val * 100))}%")
        except Exception:
            pass
        try:
            self.settings["music_volume"] = val
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def _on_music_offset_change(self, *_):
        try:
            val = float(self.music_offset.get())
        except Exception:
            val = 0.0
        val = max(-120.0, min(600.0, val))
        try:
            self.music_offset.set(val)
        except Exception:
            pass
        try:
            self.settings["music_offset"] = val
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()

    def _update_music_label(self):
        try:
            name = self.music_path.get().strip()
        except Exception:
            name = ""
        text = os.path.basename(name) if name else "(none)"
        try:
            self.music_label_widget.configure(text=text)
        except Exception:
            pass

    def load_music_track(self):
        path = filedialog.askopenfilename(
            title="Select Music Track",
            filetypes=[("Audio", "*.mp3;*.wav;*.m4a;*.aac;*.flac"), ("All files", "*.*")]
        )
        if not path:
            return
        if not os.path.exists(path):
            self.status_label.configure(text="Selected audio file not found.")
            return
        try:
            self.music_path.set(path)
        except Exception:
            self.music_path = tk.StringVar(value=path)
        self._update_music_label()
        try:
            self.last_audio_dir = os.path.dirname(path)
            self.settings["last_audio_dir"] = self.last_audio_dir
            self.settings["music_track"] = path
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()
        self.status_label.configure(text=f"Music track loaded: {os.path.basename(path)}")

    def clear_music_track(self):
        try:
            self.music_path.set("")
        except Exception:
            self.music_path = tk.StringVar(value="")
        self._update_music_label()
        try:
            self.settings.pop("music_track", None)
            save_settings(self.settings)
        except Exception:
            pass
        self._mark_dirty()
        self.status_label.configure(text="Music track cleared.")

    def export_audio_track(self):
        if not self.video_path:
            self.status_label.configure(text="Load a video before exporting audio.")
            return
        try:
            import shutil, subprocess
            ff = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
            if not ff:
                self.status_label.configure(text="FFmpeg not found for audio export.")
                return
            base = os.path.splitext(os.path.basename(self.video_path))[0]
            initdir = self.last_audio_dir or os.path.dirname(self.video_path)
            path = filedialog.asksaveasfilename(
                title="Export Audio Track",
                initialdir=initdir,
                defaultextension=".m4a",
                initialfile=f"{base}_audio.m4a",
                filetypes=[("AAC audio", "*.m4a"), ("WAV", "*.wav"), ("All files", "*.*")],
            )
            if not path:
                return
            ext = os.path.splitext(path)[1].lower()
            cmd = [ff, "-y", "-i", self.video_path, "-vn", "-map", "0:a:0?"]
            if self.reverse_enabled.get():
                cmd += ["-af", "areverse"]
            if ext == ".wav":
                cmd += ["-acodec", "pcm_s16le"]
            else:
                cmd += ["-c:a", "aac", "-b:a", "192k"]
            cmd.append(path)
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if proc.returncode == 0 and os.path.exists(path):
                self.last_audio_dir = os.path.dirname(path)
                try:
                    self.settings["last_audio_dir"] = self.last_audio_dir
                    save_settings(self.settings)
                except Exception:
                    pass
                self.status_label.configure(text=f"Audio exported: {os.path.basename(path)}")
            else:
                self.status_label.configure(text="Audio export failed (FFmpeg error).")
        except Exception as e:
            self.status_label.configure(text=f"Audio export error: {e}")

    # ---------------- Mirror / Flip button handlers ----------------
    def toggle_mirror(self):
        # Toggle the mirror flag and update button text + status
        current = self.mirror_enabled.get()
        self.mirror_enabled.set(not current)
        new_state = "ON" if not current else "OFF"
        try:
            self.mirror_btn.configure(text=f"Mirror: {new_state}")
        except Exception:
            pass
        self.status_label.configure(text=f"Mirror {'enabled' if not current else 'disabled'}.")

    def toggle_flip(self):
        # Toggle the vertical flip flag and update button text + status
        current = self.flip_enabled.get()
        self.flip_enabled.set(not current)
        new_state = "ON" if not current else "OFF"
        try:
            self.flip_btn.configure(text=f"Flip: {new_state}")
        except Exception:
            pass
        self.status_label.configure(text=f"Flip {'enabled' if not current else 'disabled'}.")

    def toggle_rotate(self):
        try:
            cur = bool(self.rotate_enabled.get())
            self.rotate_enabled.set(not cur)
            self.rotate_btn.configure(text=f"Rotate 90°: {'ON' if not cur else 'OFF'}")
            self.status_label.configure(text=f"Rotate {'enabled' if not cur else 'disabled'}.")
        except Exception:
            pass

    def toggle_reverse(self):
        current = bool(self.reverse_enabled.get())
        self.reverse_enabled.set(not current)
        new_state = 'ON' if not current else 'OFF'
        try:
            self.reverse_btn.configure(text=f"Reverse: {new_state}")
        except Exception:
            pass
        try:
            self.status_label.configure(text=f"Reverse playback {'enabled' if not current else 'disabled'}.")
        except Exception:
            pass

    # ---------------- Extra action buttons (example actions) ----------------
    def extra_preview_frame(self):
        # Capture a single-frame preview (random frame) and show it on canvas (non-blocking)
        if not self.video_path:
            self.status_label.configure(text="Load a video first for single-frame preview.")
            return

        def worker():
            try:
                import cv2
                import random

                cap = cv2.VideoCapture(self.video_path)
                if not cap.isOpened():
                    self.ui_queue.put({_STATUS: "Cannot open video for single-frame preview."})
                    return

                # Try to get frame count and pick a random frame index
                try:
                    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                except Exception:
                    frame_count = 0

                if frame_count > 1:
                    # choose a random valid frame index
                    idx = random.randrange(frame_count)
                    # Seek to that frame (some codecs/drivers work better with POS_FRAMES)
                    try:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    except Exception:
                        # fallback: try seeking by milliseconds
                        try:
                            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
                            ms = int((idx / fps) * 1000)
                            cap.set(cv2.CAP_PROP_POS_MSEC, ms)
                        except Exception:
                            pass
                else:
                    # fallback: use first frame
                    try:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    except Exception:
                        pass

                ret, frame = cap.read()
                cap.release()

                if not ret or frame is None:
                    self.ui_queue.put({_STATUS: "Failed to read frame."})
                    return

                # apply mirror/flip if set
                try:
                    if getattr(self, "mirror_enabled", None) is not None and getattr(self, "flip_enabled",
                                                                                     None) is not None:
                        if self.mirror_enabled.get() and self.flip_enabled.get():
                            frame = cv2.flip(frame, -1)
                        elif self.mirror_enabled.get():
                            frame = cv2.flip(frame, 1)
                        elif self.flip_enabled.get():
                            frame = cv2.flip(frame, 0)
                except Exception:
                    # ignore mirror/flip errors
                    pass

                try:
                    params = self.collect_params()
                except Exception:
                    params = {}

                try:
                    preview_frame = self.engine.process_frame(frame, self.selected_style.get(), self.overlays,
                                                              self.templates, params=params, preview=True)
                except Exception:
                    preview_frame = frame

                try:
                    pil_img = Image.fromarray(preview_frame[..., ::-1])
                except Exception:
                    # fallback if preview_frame is already PIL or in unexpected format
                    try:
                        pil_img = Image.fromarray(frame[..., ::-1])
                    except Exception:
                        self.ui_queue.put({_STATUS: "Failed to convert frame to image."})
                        return

                # enqueue to preview queue so main thread displays it (non-blocking)
                try:
                    if not self.preview_queue.full():
                        self.preview_queue.put_nowait(pil_img)
                    else:
                        try:
                            _ = self.preview_queue.get_nowait()
                            self.preview_queue.put_nowait(pil_img)
                        except Exception:
                            pass
                except Exception:
                    pass

                self.ui_queue.put({_STATUS: "Single-frame (random) preview updated."})
            except Exception as e:
                self.ui_queue.put({_STATUS: f"Preview error: {e}"})

        threading.Thread(target=worker, daemon=True).start()

    def extra_reset_params(self):
        # Reset all parameter variables to their defaults (if possible)
        reset_count = 0
        for k, v in list(self.param_vars.items()):
            try:
                # Find default from STYLE_PARAMS for the selected style
                sname = self.selected_style.get()
                params_def = STYLE_PARAMS.get(sname, [])
                default_val = None
                for p in params_def:
                    if p.get("key") == k:
                        default_val = p.get("default", p.get("min", 0))
                        break
                if default_val is None:
                    continue
                if isinstance(v, tk.IntVar):
                    v.set(int(default_val))
                else:
                    v.set(float(default_val))
                reset_count += 1
            except Exception:
                pass
        self.apply_theme()
        self.status_label.configure(text=f"Reset {reset_count} parameter(s).")

    # ---------------- Icon helper methods ----------------
    def set_window_icon(self, path):
        """
        Versucht iconbitmap (Windows .ico). Fallback: lädt Bild via PIL und nutzt iconphoto.
        Hält self.app_icon als Referenz (wichtig gegen GC).
        """
        if not path:
            return
        try:
            # If .ico and platform supports iconbitmap, try that first (Windows)
            if path.lower().endswith('.ico'):
                try:
                    self.root.iconbitmap(path)
                    # Also attempt to set iconphoto for platforms that respect it
                    # Try loading via PIL as well to have PhotoImage reference
                    try:
                        img = Image.open(path)
                        img = img.convert("RGBA")
                        img = img.resize((32, 32), Image.LANCZOS)
                        self.app_icon = ImageTk.PhotoImage(img)
                        try:
                            self.root.iconphoto(False, self.app_icon)
                        except Exception:
                            pass
                    except Exception:
                        pass
                    return
                except Exception:
                    # fallthrough to iconphoto if iconbitmap doesn't work
                    pass

            # fallback / cross-platform: load with PIL and use iconphoto
            img = Image.open(path)
            img = img.convert("RGBA")
            # resize reasonably (some window-managers ignore sizing)
            img = img.resize((32, 32), Image.LANCZOS)
            self.app_icon = ImageTk.PhotoImage(img)
            try:
                self.root.iconphoto(False, self.app_icon)
            except Exception:
                # older tkinter may not support iconphoto
                pass
        except Exception as e:
            print("Fehler beim Laden des Icons:", e)

    def ask_and_set_icon(self):
        """Öffnet Dialog, lässt den User eine .ico/.png/.jpg Datei wählen und setzt sie."""
        p = filedialog.askopenfilename(title="Wähle ein Icon (.ico/.png/.jpg)",
                                       filetypes=[("Icon/Images","*.ico;*.png;*.jpg;*.jpeg;*.gif"),("All files","*.*")])
        if p:
            self.set_window_icon(p)

    def load_app_icon(self, path=None):
        """
        Wrapper: wenn path angegeben -> Icon setzen,
        sonst Dialog öffnen und Icon wählen.
        """
        if path:
            self.set_window_icon(path)
        else:
            self.ask_and_set_icon()
    # -----------------------------------------------------

    def _safe_messagebox_showinfo(self, title, msg):
        # messageboxes keep system colors; use directly
        messagebox.showinfo(title, msg)

    def _safe_messagebox_showerror(self, title, msg):
        messagebox.showerror(title, msg)

    def on_close(self):
        # stop threads safely
        try:
            self._autosave_project()
        except Exception:
            pass
        self._stop_requested = True
        self.stop_preview = False
        try:
            self._stop_theme_animation()
        except Exception:
            pass
        # clear preview queue to release references
        try:
            with self.preview_queue.mutex:
                self.preview_queue.queue.clear()
        except Exception:
            pass
        # persist lightweight settings
        try:
            self.settings["preview_fps"] = int(self.preview_fps.get())
            self.settings["export_basename"] = self.export_basename.get()
            if self.output_dir:
                self.settings["last_output_dir"] = self.output_dir
            try:
                self.settings["mux_audio"] = bool(self.mux_audio.get())
            except Exception:
                pass
            try:
                self.settings["engine"] = self.engine_name.get()
                self.settings["use_vram"] = bool(self.use_vram.get())
                self.settings["open_after"] = bool(self.open_after.get())
                self.settings["theme_anim_speed"] = float(self.theme_anim_speed.get())
            except Exception:
                pass
            save_settings(self.settings)
        except Exception:
            pass
        self.root.destroy()


# If run directly (handy for testing), start GUI
if __name__ == "__main__":
    app = VideoConverterGUI()
    app.run()
