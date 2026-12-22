"""Deterministic natural-language style compiler, validator, and saver.

Turns plain-English look-dev descriptions into version 1 Blender style recipes
compatible with ``src/blender/stage.py``. Optionally queries a local Ollama
model for JSON output and falls back cleanly to the deterministic compiler on
any error or validation failure.
"""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import re
import tempfile
import urllib.error
import urllib.request

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
SET_KEYS = ("sweep", "arch", "trim", "stone", "base")
RENDER_KEYS = ("resolution", "samples", "seed", "exposure")
CAMERA_KEYS = ("scale", "target_z", "elevation")
LIGHT_KEYS = ("name", "position", "size", "power", "color")

ALLOWED_SHADING_MODES = (
    "standard", "sss", "synthwave", "realism", "cel", "flat",
    "clay", "ceramic", "maquette", "wood", "metallic_statue", "marble",
    "comic", "storybook", "pastel", "retro", "noir_neon", "monochrome",
    "hologram", "cinematic",
)

# Ordered from most specific to most general so e.g. "cyberpunk noir" -> noir_neon
# and "comic halftone" -> comic instead of falling through to broader legacy modes.
_MODE_RULES = (
    ("noir_neon", ("cyberpunk noir", "neon noir", "synthwave noir", "cyber noir", "noir_neon", "noir-neon")),
    ("monochrome", ("film noir", "black and white", "b&w", "silver screen", "monochrome", "grayscale", "greyscale", "noir")),
    ("hologram", ("hologram", "holographic", "holo", "projection", "wireframe")),
    ("comic", ("comic halftone", "halftone", "pop art", "ben-day", "comic", "graphic novel")),
    ("storybook", ("watercolor", "watercolour", "storybook", "gouache", "illustrated", "illustration", "picture book", "fairytale")),
    ("pastel", ("pastel plush", "cotton candy", "pastel", "kawaii", "macaron", "sakura", "bubblegum")),
    ("retro", ("low poly retro", "low poly", "low-poly", "retro", "ps1", "n64", "pixel", "voxel", "arcade", "8bit", "16bit")),
    ("marble", ("classical bust", "plaster bust", "marble", "alabaster", "carrara", "granite", "travertine")),
    ("metallic_statue", ("cast bronze", "bronze statue", "metallic statue", "metallic_statue", "sculpted metal", "bronze", "brass", "copper", "pewter", "patina", "statue", "trophy")),
    ("ceramic", ("porcelain", "ceramic", "glazed", "glaze", "china", "pottery", "terracotta", "stoneware")),
    ("wood", ("wooden toy", "wood toy", "carved wood", "wood", "wooden", "timber", "birch", "oak", "walnut", "balsa")),
    ("maquette", ("model kit", "maquette", "miniature", "diorama", "tabletop", "resin", "figurine", "prototype")),
    ("clay", ("claymation", "stop motion", "stop-motion", "plasticine", "polymer", "clay", "dough")),
    ("cinematic", ("golden hour", "magic hour", "film still", "cinematic", "anamorphic", "blockbuster", "editorial")),
    ("cel", ("cel", "anime", "toon", "genshin", "manga", "inked")),
    ("flat", ("flat", "2d", "graphic", "vector", "sticker")),
    ("synthwave", ("neon", "synthwave", "cyber", "cyberpunk", "vaporwave", "glow", "glowing")),
    ("sss", ("plush", "velvet", "matte", "pixar", "dreamworks", "sss", "wax")),
    ("realism", ("chrome", "metal", "metallic", "gold", "realism", "photoreal", "photorealistic", "pbr", "product", "studio")),
)

_COLOR_TOKENS = {
    "red": "#d94545",
    "crimson": "#a82038",
    "orange": "#eb7d34",
    "amber": "#f2a63b",
    "gold": "#ffd166",
    "golden": "#ffd166",
    "yellow": "#ffe36e",
    "green": "#48a868",
    "olive": "#556b2f",
    "sage": "#7a9470",
    "mint": "#7de8c2",
    "teal": "#2fb3b8",
    "cyan": "#26e8ff",
    "blue": "#4287f5",
    "navy": "#1c315c",
    "indigo": "#394085",
    "purple": "#7c4dff",
    "violet": "#9b5de5",
    "magenta": "#ff3cb4",
    "pink": "#ff85c0",
    "rose": "#e8688f",
    "coral": "#f07167",
    "brown": "#6e4b32",
    "tan": "#c9a87d",
    "slate": "#4d596b",
    "burgundy": "#6b1f33",
    "cream": "#f2e7d0",
    "white": "#f2f4f8",
    "silver": "#c4cbd4",
    "bronze": "#b87a4b",
    "brass": "#c9a34e",
    "copper": "#c46d49",
    "black": "#14161c",
    "charcoal": "#262930",
}

_MOOD_PALETTES = {
    "moody": {
        "set": {"sweep": "#12151f", "arch": "#22293b", "trim": "#c9a46b", "stone": "#282e3a", "base": "#0d0f17"},
        "lights": {"Key": "#ffe0bd", "Fill": "#6d8db5", "Rim": "#ffd182"},
        "world": [0.05, 0.06, 0.10],
        "key_power": 640, "fill_power": 210, "rim_power": 960,
    },
    "sunset": {
        "set": {"sweep": "#3b2333", "arch": "#7a4048", "trim": "#ffc069", "stone": "#694542", "base": "#21151d"},
        "lights": {"Key": "#ffb774", "Fill": "#9e8ad9", "Rim": "#ffd27d"},
        "world": [0.22, 0.14, 0.16],
        "key_power": 740, "fill_power": 300, "rim_power": 940,
    },
    "ocean": {
        "set": {"sweep": "#14364a", "arch": "#28647d", "trim": "#6ef0e8", "stone": "#b8d5dc", "base": "#0d2230"},
        "lights": {"Key": "#e6f9ff", "Fill": "#5dc4e8", "Rim": "#8ef7ea"},
        "world": [0.09, 0.20, 0.28],
        "key_power": 690, "fill_power": 360, "rim_power": 880,
    },
    "forest": {
        "set": {"sweep": "#192e25", "arch": "#2f5742", "trim": "#d9c17a", "stone": "#8c9c87", "base": "#101e18"},
        "lights": {"Key": "#ffeccf", "Fill": "#7cc4a0", "Rim": "#d9f0a8"},
        "world": [0.09, 0.16, 0.12],
        "key_power": 680, "fill_power": 320, "rim_power": 840,
    },
    "pastel": {
        "set": {"sweep": "#d9b8cc", "arch": "#f0d6e4", "trim": "#ffd6a5", "stone": "#f5eef0", "base": "#9e7d92"},
        "lights": {"Key": "#fff4ec", "Fill": "#cce6ff", "Rim": "#ffe0f0"},
        "world": [0.40, 0.35, 0.40],
        "key_power": 620, "fill_power": 420, "rim_power": 760,
    },
    "cyber": {
        "set": {"sweep": "#120f24", "arch": "#231742", "trim": "#ffc578", "stone": "#181822", "base": "#0d0c14"},
        "lights": {"Key": "#ff3cb4", "Fill": "#26f0ff", "Rim": "#ffd166"},
        "world": [0.04, 0.03, 0.08],
        "key_power": 680, "fill_power": 540, "rim_power": 980,
    },
    "warm": {
        "set": {"sweep": "#3b2b26", "arch": "#694a3c", "trim": "#ffc87a", "stone": "#d8c5b2", "base": "#241916"},
        "lights": {"Key": "#ffdfb8", "Fill": "#c7d7eb", "Rim": "#ffd185"},
        "world": [0.18, 0.14, 0.12],
        "key_power": 700, "fill_power": 340, "rim_power": 860,
    },
    "icy": {
        "set": {"sweep": "#23364f", "arch": "#6b92b8", "trim": "#a8ecff", "stone": "#e2eff7", "base": "#172536"},
        "lights": {"Key": "#f0f9ff", "Fill": "#8cc8ff", "Rim": "#c9f6ff"},
        "world": [0.24, 0.34, 0.46],
        "key_power": 700, "fill_power": 380, "rim_power": 900,
    },
}

_MOOD_ALIASES = (
    ("cyber", ("cyber", "cyberpunk", "synthwave", "vaporwave", "neon", "retrowave", "hologram", "holographic")),
    ("moody", ("moody", "noir", "dark", "midnight", "dramatic")),
    ("sunset", ("sunset", "dusk", "twilight", "golden")),
    ("ocean", ("ocean", "sea", "aqua", "marine", "underwater")),
    ("forest", ("forest", "moss", "emerald", "woodland", "jungle")),
    ("pastel", ("pastel", "sakura", "candy", "cotton", "bubblegum")),
    ("icy", ("icy", "arctic", "frost", "glacial", "snow", "winter")),
    ("warm", ("warm", "cozy", "amber", "hearth")),
)

_MODE_BASE_PALETTES = {
    "cel": {
        "set": {"sweep": "#5f87b8", "arch": "#9bc0eb", "trim": "#ffe89e", "stone": "#f3f5fa", "base": "#3b5a85"},
        "lights": {"Key": "#fff8ee", "Fill": "#c9e2ff", "Rim": "#ffffff"},
        "world": [0.32, 0.44, 0.62],
        "key_power": 820, "fill_power": 280, "rim_power": 920,
    },
    "flat": {
        "set": {"sweep": "#2b3348", "arch": "#3d4966", "trim": "#ffd27d", "stone": "#cfd6e6", "base": "#202638"},
        "lights": {"Key": "#ffffff", "Fill": "#ffffff", "Rim": "#ffffff"},
        "world": [0.25, 0.28, 0.36],
        "key_power": 520, "fill_power": 520, "rim_power": 460,
    },
    "synthwave": _MOOD_PALETTES["cyber"],
    "sss": {
        "set": {"sweep": "#1f283b", "arch": "#364666", "trim": "#e8b86d", "stone": "#d8d2c7", "base": "#1a2130"},
        "lights": {"Key": "#ffdfb8", "Fill": "#5ad2de", "Rim": "#ffd17a"},
        "world": [0.12, 0.16, 0.24],
        "key_power": 720, "fill_power": 380, "rim_power": 1000,
    },
    "realism": {
        "set": {"sweep": "#2a2d34", "arch": "#3b3f48", "trim": "#9fa6b2", "stone": "#464a54", "base": "#22252b"},
        "lights": {"Key": "#fff5ea", "Fill": "#dce8f7", "Rim": "#f5f8ff"},
        "world": [0.16, 0.17, 0.20],
        "key_power": 720, "fill_power": 340, "rim_power": 640,
    },
    "standard": {
        "set": {"sweep": "#38717b", "arch": "#83bcb8", "trim": "#ffc578", "stone": "#e9dcbb", "base": "#204456"},
        "lights": {"Key": "#ffe7ce", "Fill": "#c2e1ff", "Rim": "#fff2dc"},
        "world": [0.19, 0.22, 0.27],
        "key_power": 650, "fill_power": 350, "rim_power": 760,
    },
    "clay": {
        "set": {"sweep": "#5e4338", "arch": "#b88a70", "trim": "#f0c987", "stone": "#e8d8c5", "base": "#3b2922"},
        "lights": {"Key": "#ffebd2", "Fill": "#cde0f0", "Rim": "#ffd9a8"},
        "world": [0.22, 0.18, 0.15],
        "key_power": 680, "fill_power": 390, "rim_power": 820,
    },
    "ceramic": {
        "set": {"sweep": "#3a4554", "arch": "#c8d0db", "trim": "#e2cfa8", "stone": "#f2efe9", "base": "#262f3b"},
        "lights": {"Key": "#fffaf2", "Fill": "#d6e5f5", "Rim": "#ffffff"},
        "world": [0.24, 0.26, 0.30],
        "key_power": 740, "fill_power": 380, "rim_power": 860,
    },
    "maquette": {
        "set": {"sweep": "#444850", "arch": "#737882", "trim": "#d6b98b", "stone": "#d1ccc2", "base": "#2b2e33"},
        "lights": {"Key": "#fff2e0", "Fill": "#c8d6e6", "Rim": "#ffdfb0"},
        "world": [0.18, 0.19, 0.22],
        "key_power": 700, "fill_power": 360, "rim_power": 760,
    },
    "wood": {
        "set": {"sweep": "#3e2d23", "arch": "#876146", "trim": "#e6bc7a", "stone": "#d9c2a3", "base": "#241913"},
        "lights": {"Key": "#ffe6c4", "Fill": "#c9d4e0", "Rim": "#ffd391"},
        "world": [0.19, 0.15, 0.11],
        "key_power": 700, "fill_power": 340, "rim_power": 820,
    },
    "metallic_statue": {
        "set": {"sweep": "#1f2229", "arch": "#383d47", "trim": "#c9965c", "stone": "#4c4640", "base": "#14161a"},
        "lights": {"Key": "#ffe1bd", "Fill": "#8ca3bf", "Rim": "#ffcf8a"},
        "world": [0.10, 0.10, 0.12],
        "key_power": 760, "fill_power": 280, "rim_power": 960,
    },
    "marble": {
        "set": {"sweep": "#2e333d", "arch": "#d6d4cf", "trim": "#cfc1a3", "stone": "#eeebe4", "base": "#1e2128"},
        "lights": {"Key": "#fff9f0", "Fill": "#d0dceb", "Rim": "#ffffff"},
        "world": [0.22, 0.23, 0.26],
        "key_power": 720, "fill_power": 360, "rim_power": 840,
    },
    "comic": {
        "set": {"sweep": "#2f5f9e", "arch": "#f0c94b", "trim": "#ff6352", "stone": "#faf6eb", "base": "#1c3861"},
        "lights": {"Key": "#fff9ed", "Fill": "#b8d8ff", "Rim": "#fff2b2"},
        "world": [0.28, 0.34, 0.44],
        "key_power": 820, "fill_power": 300, "rim_power": 940,
    },
    "storybook": {
        "set": {"sweep": "#6e8f8c", "arch": "#e3cfa6", "trim": "#f2b880", "stone": "#f7efe0", "base": "#445c5a"},
        "lights": {"Key": "#fff2d9", "Fill": "#cbe0eb", "Rim": "#ffe5bf"},
        "world": [0.30, 0.28, 0.24],
        "key_power": 640, "fill_power": 420, "rim_power": 760,
    },
    "pastel": _MOOD_PALETTES["pastel"],
    "retro": {
        "set": {"sweep": "#1e2140", "arch": "#36467a", "trim": "#47e6c9", "stone": "#c7b8f5", "base": "#131529"},
        "lights": {"Key": "#ffd48a", "Fill": "#56d4ff", "Rim": "#ff7ad9"},
        "world": [0.10, 0.11, 0.22],
        "key_power": 700, "fill_power": 420, "rim_power": 920,
    },
    "noir_neon": _MOOD_PALETTES["cyber"],
    "monochrome": {
        "set": {"sweep": "#141518", "arch": "#363840", "trim": "#d6d9e0", "stone": "#696d78", "base": "#0b0c0e"},
        "lights": {"Key": "#f5f6fa", "Fill": "#7d828f", "Rim": "#ffffff"},
        "world": [0.06, 0.06, 0.07],
        "key_power": 780, "fill_power": 180, "rim_power": 980,
    },
    "hologram": {
        "set": {"sweep": "#0b1424", "arch": "#153252", "trim": "#38f2ff", "stone": "#1c4166", "base": "#070d17"},
        "lights": {"Key": "#5ceeff", "Fill": "#3085ff", "Rim": "#85ffff"},
        "world": [0.03, 0.07, 0.12],
        "key_power": 620, "fill_power": 460, "rim_power": 960,
    },
    "cinematic": {
        "set": {"sweep": "#2b1f2d", "arch": "#69413f", "trim": "#ffc16e", "stone": "#99705b", "base": "#17111a"},
        "lights": {"Key": "#ffbe73", "Fill": "#6d89bd", "Rim": "#ffd485"},
        "world": [0.14, 0.10, 0.12],
        "key_power": 800, "fill_power": 260, "rim_power": 1000,
    },
}

_OLLAMA_SYSTEM_PROMPT = (
    "Return ONLY valid JSON for a Blender v1 style recipe with keys: "
    "version (1), name (string), render {resolution, samples, seed, exposure}, "
    "camera {scale, target_z, elevation}, "
    "set {sweep, arch, trim, stone, base} (all #rrggbb hex strings), "
    "lights (array of 3 objects with name, position [x,y,z], size, power, color #rrggbb), "
    "world ([r,g,b] floats 0..1), and "
    "shading {mode, roughness, metallic, subsurface, clearcoat, bloom, outline, trimEmissive}. "
    f"Allowed shading.mode values: {', '.join(ALLOWED_SHADING_MODES)}."
)


def _is_real(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_hex(value) -> bool:
    return isinstance(value, str) and bool(HEX_COLOR_RE.match(value))


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    raw = hex_color.lstrip("#")
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    r, g, b = (max(0, min(255, int(round(c)))) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _mix_hex(a: str, b: str, weight_b: float) -> str:
    ra, ga, ba = _hex_to_rgb(a)
    rb, gb, bb = _hex_to_rgb(b)
    w = max(0.0, min(1.0, weight_b))
    return _rgb_to_hex((
        ra * (1.0 - w) + rb * w,
        ga * (1.0 - w) + gb * w,
        ba * (1.0 - w) + bb * w,
    ))


def _scale_hex(hex_color: str, factor: float) -> str:
    r, g, b = _hex_to_rgb(hex_color)
    return _rgb_to_hex((r * factor, g * factor, b * factor))


def validate_style_recipe(data: dict) -> dict:
    """Validate a version 1 style recipe dict; raise ``ValueError`` if invalid."""
    if not isinstance(data, dict):
        raise ValueError("Style recipe must be a JSON object.")
    if not _is_int(data.get("version")) or data["version"] != 1:
        raise ValueError("Style recipe 'version' must be integer 1.")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Style recipe 'name' must be a non-empty string.")

    render = data.get("render")
    if not isinstance(render, dict):
        raise ValueError("Style recipe 'render' must be an object.")
    for key in RENDER_KEYS:
        if key not in render:
            raise ValueError(f"Style recipe 'render.{key}' is required.")
    if not _is_int(render["resolution"]) or render["resolution"] <= 0:
        raise ValueError("Style recipe 'render.resolution' must be a positive integer.")
    if not _is_int(render["samples"]) or render["samples"] <= 0:
        raise ValueError("Style recipe 'render.samples' must be a positive integer.")
    if not _is_int(render["seed"]):
        raise ValueError("Style recipe 'render.seed' must be an integer.")
    if not _is_real(render["exposure"]):
        raise ValueError("Style recipe 'render.exposure' must be a finite number.")

    camera = data.get("camera")
    if not isinstance(camera, dict):
        raise ValueError("Style recipe 'camera' must be an object.")
    for key in CAMERA_KEYS:
        if key not in camera or not _is_real(camera[key]):
            raise ValueError(f"Style recipe 'camera.{key}' must be a finite number.")
    if camera["scale"] <= 0:
        raise ValueError("Style recipe 'camera.scale' must be positive.")

    palette = data.get("set")
    if not isinstance(palette, dict):
        raise ValueError("Style recipe 'set' must be an object.")
    for key in SET_KEYS:
        if not _is_hex(palette.get(key)):
            raise ValueError(f"Style recipe 'set.{key}' must be a #rrggbb hex color.")

    lights = data.get("lights")
    if not isinstance(lights, list) or len(lights) != 3:
        raise ValueError("Style recipe 'lights' must be a list of exactly 3 lights.")
    for idx, lamp in enumerate(lights):
        if not isinstance(lamp, dict):
            raise ValueError(f"Light {idx} must be an object.")
        for key in LIGHT_KEYS:
            if key not in lamp:
                raise ValueError(f"Light {idx} is missing '{key}'.")
        if not isinstance(lamp["name"], str) or not lamp["name"].strip():
            raise ValueError(f"Light {idx} 'name' must be a non-empty string.")
        pos = lamp["position"]
        if not isinstance(pos, (list, tuple)) or len(pos) != 3 or not all(_is_real(v) for v in pos):
            raise ValueError(f"Light {idx} 'position' must be 3 finite numbers.")
        if not _is_real(lamp["size"]) or lamp["size"] <= 0:
            raise ValueError(f"Light {idx} 'size' must be a positive number.")
        if not _is_real(lamp["power"]) or lamp["power"] < 0:
            raise ValueError(f"Light {idx} 'power' must be a non-negative number.")
        if not _is_hex(lamp["color"]):
            raise ValueError(f"Light {idx} 'color' must be a #rrggbb hex color.")

    world = data.get("world")
    if not isinstance(world, (list, tuple)) or len(world) != 3 or not all(_is_real(v) and 0.0 <= v <= 1.0 for v in world):
        raise ValueError("Style recipe 'world' must be 3 numbers in [0, 1].")

    shading = data.get("shading")
    if not isinstance(shading, dict):
        raise ValueError("Style recipe 'shading' must be an object.")
    mode = shading.get("mode")
    if mode is not None and mode not in ALLOWED_SHADING_MODES:
        raise ValueError(f"Style recipe 'shading.mode' must be one of: {', '.join(ALLOWED_SHADING_MODES)}.")
    return data


def _detect_mode(lower: str, tokens: set[str]) -> str:
    if "noir" in tokens and tokens.intersection({"cyber", "cyberpunk", "neon", "synthwave", "vaporwave", "rain", "magenta", "cyan"}):
        return "noir_neon"
    for mode, keywords in _MODE_RULES:
        for kw in keywords:
            if " " in kw or "-" in kw or "&" in kw or "_" in kw:
                if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", lower):
                    return mode
            elif kw in tokens:
                return mode
    return "standard"


def _has_material_metal(lower: str, tokens: set[str]) -> bool:
    """Distinguish metallic surfaces from phrases like 'warm gold rim light'."""
    direct_metal = {"chrome", "metal", "metallic", "bronze", "steel", "brass", "silver", "copper", "iron", "titanium"}
    if tokens.intersection(direct_metal):
        return True
    if "gold" not in tokens:
        return False
    # Ignore 'gold' when it only modifies a light/accent phrase.
    cleaned = re.sub(r"\bgold\s+(rim|key|fill|light|lighting|glow|halo|sun|hour|accent)\b", "", lower)
    return bool(re.search(r"\bgold\b", cleaned))


def _build_shading(lower: str, tokens: set[str], mode: str) -> dict:
    shading: dict = {"mode": mode}

    if tokens.intersection({"matte", "chalk", "felt"}):
        shading["roughness"] = 0.85
    elif mode in ("clay", "pastel") or tokens.intersection({"clay", "claymation", "plush", "velvet"}):
        shading["roughness"] = 0.82
    elif mode == "wood":
        shading["roughness"] = 0.68
    elif mode == "retro":
        shading["roughness"] = 0.55
    elif mode == "hologram":
        shading["roughness"] = 0.15
    elif tokens.intersection({"chrome", "metal", "metallic", "steel", "silver", "mirror", "polished"}):
        shading["roughness"] = 0.18
    elif mode == "ceramic" or tokens.intersection({"glossy", "ceramic", "plastic", "lacquer", "vinyl", "porcelain", "toy", "enamel"}):
        shading["roughness"] = 0.22
    elif mode == "marble":
        shading["roughness"] = 0.26
    elif mode == "metallic_statue" or tokens.intersection({"brushed", "satin", "bronze", "brass", "copper"}):
        shading["roughness"] = 0.28
    elif mode == "cinematic":
        shading["roughness"] = 0.38
    elif mode == "monochrome":
        shading["roughness"] = 0.42
    else:
        shading["roughness"] = 0.45

    shading["metallic"] = 0.85 if mode == "metallic_statue" or _has_material_metal(lower, tokens) else 0.0

    if mode in ("clay", "ceramic", "pastel") or tokens.intersection({"clay", "claymation", "sss", "wax", "porcelain", "skin", "plush", "velvet"}):
        shading["subsurface"] = 0.14
    elif mode == "sss":
        shading["subsurface"] = 0.08

    if mode in ("ceramic", "maquette") or tokens.intersection({"glossy", "lacquer", "ceramic", "toy", "vinyl", "enamel", "acrylic"}):
        shading["clearcoat"] = 0.55
    elif mode == "realism":
        shading["clearcoat"] = 0.15

    if mode in ("hologram", "noir_neon", "synthwave") or tokens.intersection({"glow", "glowing", "neon", "bloom", "cyber", "cyberpunk", "synthwave", "vaporwave", "hologram", "holographic"}):
        shading["bloom"] = 0.4
        shading["trimEmissive"] = True

    if re.search(r"\b(no|without)\s+outlines?\b|\blineless\b", lower):
        shading["outline"] = 0.0
    elif mode in ("comic", "storybook", "cel") or tokens.intersection({"ink", "inked", "outline", "outlined", "cel", "comic", "manga", "anime", "toon", "genshin"}):
        shading["outline"] = 0.015

    return shading


def _pick_palette(tokens: set[str], mode: str) -> dict:
    matched_moods = []
    for mood, keywords in _MOOD_ALIASES:
        if tokens.intersection(keywords):
            matched_moods.append(_MOOD_PALETTES[mood])

    base = copy.deepcopy(matched_moods[0] if matched_moods else _MODE_BASE_PALETTES[mode])
    if len(matched_moods) > 1:
        secondary = matched_moods[1]
        base["set"]["sweep"] = _mix_hex(base["set"]["sweep"], secondary["set"]["sweep"], 0.45)
        base["set"]["arch"] = _mix_hex(base["set"]["arch"], secondary["set"]["arch"], 0.55)
        base["set"]["stone"] = _mix_hex(base["set"]["stone"], secondary["set"]["stone"], 0.40)
        base["lights"]["Fill"] = _mix_hex(base["lights"]["Fill"], secondary["lights"]["Fill"], 0.5)
        base["world"] = [round((a + b) * 0.5, 3) for a, b in zip(base["world"], secondary["world"])]
    return base


def _apply_color_tokens(lower: str, ordered_tokens: list[str], palette: dict) -> None:
    """Apply explicit color words to targeted lights or harmoniously to the set."""
    used_colors: set[str] = set()
    for role, target in (("rim", "Rim"), ("key", "Key"), ("fill", "Fill")):
        match = re.search(rf"\b({'|'.join(_COLOR_TOKENS)})\s+{role}\b", lower)
        if match:
            swatch = _COLOR_TOKENS[match.group(1)]
            palette["lights"][target] = swatch
            if role == "rim":
                palette["set"]["trim"] = _mix_hex(palette["set"]["trim"], swatch, 0.75)
            used_colors.add(match.group(1))

    extras = [_COLOR_TOKENS[tok] for tok in ordered_tokens if tok in _COLOR_TOKENS and tok not in used_colors]
    if not extras:
        return
    primary = extras[0]
    palette["set"]["arch"] = _mix_hex(palette["set"]["arch"], primary, 0.45)
    palette["set"]["sweep"] = _mix_hex(palette["set"]["sweep"], _scale_hex(primary, 0.55), 0.35)
    if len(extras) > 1:
        palette["set"]["trim"] = _mix_hex(palette["set"]["trim"], extras[1], 0.7)
        palette["lights"]["Fill"] = _mix_hex(palette["lights"]["Fill"], extras[1], 0.55)


def _derive_name(description: str, name: str | None) -> str:
    if isinstance(name, str) and name.strip():
        return name.strip()[:48]
    stopwords = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "the", "to", "with", "without"}
    words = re.findall(r"[A-Za-z0-9]+", description)[:5]
    while len(words) > 1 and words[-1].lower() in stopwords:
        words.pop()
    short = " ".join(words).strip()
    if not short:
        return "Custom style"
    return (short[:42].rstrip()).title()


def _light_sizes(mode: str) -> tuple[float, float, float]:
    if mode in ("cel", "comic"):
        return 0.85, 5.4, 0.95
    if mode in ("flat", "storybook"):
        return 7.0, 7.0, 7.0
    if mode in ("realism", "ceramic", "marble", "metallic_statue"):
        return 4.8, 6.0, 3.4
    if mode in ("monochrome", "cinematic", "noir_neon"):
        return 2.4, 5.8, 1.8
    return 3.8, 5.0, 2.3


def _compile_deterministic(description: str, name: str | None = None) -> dict:
    lower = description.lower()
    ordered_tokens = re.findall(r"[a-z0-9]+", lower)
    tokens = set(ordered_tokens)
    mode = _detect_mode(lower, tokens)
    shading = _build_shading(lower, tokens, mode)
    palette = _pick_palette(tokens, mode)
    _apply_color_tokens(lower, ordered_tokens, palette)

    if "rim" in tokens:
        palette["rim_power"] = max(palette["rim_power"], 980)
    if tokens.intersection({"moody", "noir", "dark"}):
        palette["fill_power"] = min(palette["fill_power"], 260)

    k_size, f_size, r_size = _light_sizes(mode)
    recipe = {
        "version": 1,
        "name": _derive_name(description, name),
        "render": {"resolution": 864, "samples": 12, "seed": 73, "exposure": 0.0},
        "camera": {"scale": 5.05, "target_z": 1.74, "elevation": 9.0},
        "set": palette["set"],
        "lights": [
            {"name": "Key", "position": [-3.8, -4.5, 6.2], "size": k_size, "power": palette["key_power"], "color": palette["lights"]["Key"]},
            {"name": "Fill", "position": [4.2, -3.0, 3.6], "size": f_size, "power": palette["fill_power"], "color": palette["lights"]["Fill"]},
            {"name": "Rim", "position": [1.6, 2.2, 5.3], "size": r_size, "power": palette["rim_power"], "color": palette["lights"]["Rim"]},
        ],
        "world": palette["world"],
        "shading": shading,
    }
    return validate_style_recipe(recipe)


def _merge_defaults(candidate: dict, fallback: dict) -> dict:
    """Fill missing keys from the deterministic baseline without mutating either input."""
    merged = copy.deepcopy(fallback)
    if not isinstance(candidate, dict):
        return merged
    for key, value in candidate.items():
        if key in ("render", "camera", "set", "shading") and isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key].update(value)
        else:
            merged[key] = value
    return merged


def _query_ollama(description: str, name: str | None, fallback: dict, model: str, url: str) -> dict | None:
    endpoint = f"{url.rstrip('/')}/api/generate"
    user_prompt = f"Style description: {description.strip()}"
    if name and name.strip():
        user_prompt += f"\nPreferred name: {name.strip()}"
    payload = json.dumps({
        "model": model.strip(),
        "system": _OLLAMA_SYSTEM_PROMPT,
        "prompt": user_prompt,
        "stream": False,
        "format": "json",
    }).encode("utf-8")
    req = urllib.request.Request(endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            envelope = json.loads(resp.read().decode("utf-8"))
        raw = envelope.get("response", "")
        candidate = json.loads(raw) if isinstance(raw, str) else raw
        merged = _merge_defaults(candidate, fallback)
        if name and name.strip():
            merged["name"] = name.strip()[:48]
        return validate_style_recipe(merged)
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, TypeError, KeyError):
        return None


def compile_style_description(
    description: str,
    name: str | None = None,
    ollama_model: str = "",
    ollama_url: str = "http://127.0.0.1:11434",
) -> dict:
    """Compile a natural-language description into a validated v1 style recipe."""
    text = (description or "").strip()
    if not text:
        raise ValueError("Style description must not be empty.")
    deterministic = _compile_deterministic(text, name=name)
    if ollama_model and ollama_model.strip():
        generated = _query_ollama(text, name, deterministic, ollama_model, ollama_url)
        if generated is not None:
            return generated
    return deterministic


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    if slug.startswith("custom_"):
        slug = slug[len("custom_"):]
    return (slug[:40].strip("_")) or "style"


def save_custom_style(data: dict, styles_dir: str | Path, name: str | None = None) -> dict:
    """Validate and atomically write a custom style JSON as ``custom_<slug>.json``."""
    recipe = copy.deepcopy(data)
    if isinstance(name, str) and name.strip():
        recipe["name"] = name.strip()
    validate_style_recipe(recipe)

    target_dir = Path(styles_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = f"custom_{_slugify(recipe['name'])}"
    filename = f"{stem}.json"
    target_path = target_dir / filename

    payload = json.dumps(recipe, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{stem}_", suffix=".tmp", dir=str(target_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return {"id": stem, "name": recipe["name"], "path": f"config/styles/{filename}"}
