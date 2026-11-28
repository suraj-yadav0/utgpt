#
# mirage_vision.py
#
# Provides on-device visual perception pipeline for UTGPT using Cactus Mirage.
# Converts attached images into token-efficient structured visual observation blocks
# for instruct and text LLMs (Visually-Augmented Generation).
#

import os
import sys
import glob
import json
import hashlib
import platform
import threading
import urllib.request
import urllib.error

# Ensure bundled backend modules are discoverable
backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)


def _setup_bundled_dependencies():
    try:
        from PIL import Image
        return
    except ImportError:
        pass
    machine = platform.machine().lower()
    arch = "aarch64" if ("aarch64" in machine or "arm64" in machine) else "x86_64"
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "cactus", arch),
        f"/opt/click.ubuntu.com/utgpt.surajyadav/current/assets/cactus/{arch}",
    ]
    for c in candidates:
        if os.path.isdir(c) and os.path.isdir(os.path.join(c, "PIL")) and c not in sys.path:
            sys.path.insert(0, c)
            break


_setup_bundled_dependencies()

try:
    from PIL import Image, ImageStat
except ImportError:
    Image = None
    ImageStat = None

try:
    from cactus import Mirage
except ImportError:
    try:
        import cactus
        Mirage = getattr(cactus, "Mirage", None)
    except ImportError:
        Mirage = None

MIRAGE_DOWNLOAD_URLS = [
    "https://huggingface.co/Cactus-Compute/mirage/resolve/76c1e9e53381aca8fc3843c636216c96ff220122/mirage.cact",
    "https://github.com/suraj-yadav0/utgpt/releases/download/v1.0.0/mirage.cact",
    "https://github.com/suraj-yadav0/utgpt/releases/download/v0.0.2/mirage.cact",
    "https://huggingface.co/Cactus-Compute/mirage/resolve/main/mirage.cact",
]
MIRAGE_DOWNLOAD_URL = MIRAGE_DOWNLOAD_URLS[0]
MIRAGE_DIR = os.path.join(os.path.expanduser("~/.local/share/utgpt.surajyadav/models"), "mirage")
MIRAGE_MODEL_FILE = os.path.join(MIRAGE_DIR, "mirage.cact")

_MIRAGE_INSTANCE = None
_MIRAGE_LOCK = threading.Lock()

_MIRAGE_DOWNLOADING = False
_MIRAGE_PROGRESS = 0
_MIRAGE_ERROR = ""
_STATUS_LOCK = threading.Lock()
_EVENT_CALLBACK = None

_CACHE_LOCK = threading.Lock()
_PERCEPTION_CACHE = {}
_PERCEPTION_RAW_CACHE = {}
_PATH_STAT_CACHE = {}


def set_event_callback(callback):
    """
    Registers an event dispatch callback for status updates (e.g. PyOtherSide bridge).
    """
    global _EVENT_CALLBACK
    _EVENT_CALLBACK = callback


def _emit_status(status_payload):
    if _EVENT_CALLBACK:
        try:
            _EVENT_CALLBACK("mirage_status", status_payload)
        except Exception:
            pass


def _find_libcactus():
    """
    Locates the bundled or cached libcactus.so engine for the active CPU architecture.
    """
    machine = platform.machine().lower()
    arch = "aarch64" if ("aarch64" in machine or "arm64" in machine) else "x86_64"

    # 1. Bundled assets in source / build tree
    assets_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "cactus", arch)
    bundled_so = os.path.join(assets_dir, "libcactus.so")
    if os.path.exists(bundled_so):
        return bundled_so

    # 2. Installed app directory in Ubuntu Touch
    data_dir_so = os.path.join("/opt/click.ubuntu.com/utgpt.surajyadav/current/assets/cactus", arch, "libcactus.so")
    if os.path.exists(data_dir_so):
        return data_dir_so

    # 3. Cache directory
    cache_so = os.path.expanduser("~/.cache/cactus/engine/4.1.4/f4ab2741203a282c6e7b89983de2b5e5b2e805a8/libcactus.so")
    if os.path.exists(cache_so):
        return cache_so

    return None


def _get_writable_mirage_dir():
    """
    Returns the primary app models directory if writable, or falls back to
    a writable directory in /tmp for testing or restricted environments.
    """
    primary = MIRAGE_DIR
    try:
        os.makedirs(primary, exist_ok=True)
        test_file = os.path.join(primary, ".write_test")
        with open(test_file, "w") as f:
            f.write("ok")
        os.remove(test_file)
        return primary
    except (OSError, IOError):
        fallback = os.path.join("/tmp", "utgpt_models", "mirage")
        try:
            os.makedirs(fallback, exist_ok=True)
        except OSError:
            pass
        return fallback


def is_mirage_ready():
    """
    Checks if the Mirage model is ready for local inference without triggering downloads.
    """
    global _MIRAGE_INSTANCE
    if _MIRAGE_INSTANCE is not None:
        return True
    path = get_mirage_model_path()
    return bool(path and os.path.exists(path) and os.path.getsize(path) > 1024 * 1024)


def get_mirage_model_path():
    """
    Returns the path to the Mirage model file, searching standard locations,
    writable fallbacks, Hugging Face snapshots, and assets.
    """
    candidates = [
        MIRAGE_MODEL_FILE,
        os.path.join("/tmp", "utgpt_models", "mirage", "mirage.cact"),
    ]
    writable_dir = _get_writable_mirage_dir()
    if writable_dir not in (MIRAGE_DIR, os.path.join("/tmp", "utgpt_models", "mirage")):
        candidates.append(os.path.join(writable_dir, "mirage.cact"))

    # Discover cached Hugging Face snapshots
    hf_glob = os.path.expanduser(
        "~/.cache/huggingface/hub/models--Cactus-Compute--mirage/snapshots/*/mirage.cact"
    )
    candidates.extend(glob.glob(hf_glob))

    # Bundled assets in source tree or installed click package
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(root_dir, "assets", "cactus", "mirage.cact"))
    candidates.append(
        "/opt/click.ubuntu.com/utgpt.surajyadav/current/assets/cactus/mirage.cact"
    )

    for path in candidates:
        if path and os.path.exists(path) and os.path.getsize(path) > 1024 * 1024:
            return path

    return MIRAGE_MODEL_FILE


def initialize_mirage():
    """
    Ensures pre-cached weights are linked to the app model file if present.
    """
    if is_mirage_ready():
        return

    snapshot_glob = os.path.expanduser(
        "~/.cache/huggingface/hub/models--Cactus-Compute--mirage/snapshots/*/mirage.cact"
    )
    snapshots = glob.glob(snapshot_glob)
    if snapshots:
        snapshot_path = snapshots[0]
        if os.path.exists(snapshot_path) and os.path.getsize(snapshot_path) > 1024 * 1024:
            target_dir = _get_writable_mirage_dir()
            target_file = os.path.join(target_dir, "mirage.cact")
            if not os.path.exists(target_file):
                try:
                    try:
                        os.symlink(snapshot_path, target_file)
                    except OSError:
                        import shutil
                        shutil.copy2(snapshot_path, target_file)
                except OSError:
                    pass


def get_mirage_status():
    """
    Returns the current status of the Mirage vision model.
    """
    with _STATUS_LOCK:
        if _MIRAGE_DOWNLOADING:
            return {
                "status": "downloading",
                "progress": _MIRAGE_PROGRESS,
                "error": "",
                "downloaded": False,
                "size_mb": 0.0
            }
        if is_mirage_ready():
            size_mb = 21.6
            path = get_mirage_model_path()
            if os.path.exists(path):
                try:
                    size_mb = round(os.path.getsize(path) / (1024 * 1024), 1)
                except OSError:
                    size_mb = 21.6
            return {
                "status": "ready",
                "progress": 100,
                "error": "",
                "downloaded": True,
                "size_mb": size_mb
            }
        if _MIRAGE_ERROR:
            return {
                "status": "error",
                "progress": 0,
                "error": _MIRAGE_ERROR,
                "downloaded": False,
                "size_mb": 0.0
            }
        return {
            "status": "not_downloaded",
            "progress": 0,
            "error": "",
            "downloaded": False,
            "size_mb": 0.0
        }


def download_mirage_thread(urls=None, progress_callback=None):
    global _MIRAGE_DOWNLOADING, _MIRAGE_PROGRESS, _MIRAGE_ERROR, _MIRAGE_INSTANCE
    with _STATUS_LOCK:
        _MIRAGE_DOWNLOADING = True
        _MIRAGE_PROGRESS = 0
        _MIRAGE_ERROR = ""
    _emit_status({"status": "downloading", "progress": 0, "error": ""})

    target_dir = _get_writable_mirage_dir()
    os.makedirs(target_dir, exist_ok=True)
    temp_file = os.path.join(target_dir, "mirage.cact.tmp")
    dest_file = os.path.join(target_dir, "mirage.cact")

    if urls is None:
        candidate_urls = list(MIRAGE_DOWNLOAD_URLS)
    elif isinstance(urls, str):
        candidate_urls = [urls]
    else:
        candidate_urls = list(urls)

    last_error = ""
    download_success = False

    for candidate_url in candidate_urls:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError:
                pass

        try:
            req = urllib.request.Request(
                candidate_url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                total_size = resp.headers.get("Content-Length")
                total_bytes = int(total_size) if total_size and total_size.isdigit() else 22 * 1024 * 1024
                downloaded = 0
                chunk_size = 65536
                last_progress = 0

                with open(temp_file, "wb") as f:
                    while True:
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        prog = min(99, int((downloaded / total_bytes) * 100))
                        if prog != last_progress:
                            last_progress = prog
                            with _STATUS_LOCK:
                                _MIRAGE_PROGRESS = prog
                            _emit_status({"status": "downloading", "progress": prog, "error": ""})
                            if progress_callback:
                                try:
                                    progress_callback(prog)
                                except Exception:
                                    pass

            if os.path.exists(temp_file) and os.path.getsize(temp_file) > 1024 * 1024:
                if os.path.exists(dest_file):
                    try:
                        os.remove(dest_file)
                    except OSError:
                        pass
                os.rename(temp_file, dest_file)
                download_success = True
                break
        except Exception as e:
            last_error = str(e)
            continue

    if download_success:
        # Pre-warm Cactus Mirage instance if available
        if Mirage is not None:
            try:
                lib_path = _find_libcactus()
                if lib_path:
                    os.environ["CACTUS_LIB_PATH"] = lib_path
                with _MIRAGE_LOCK:
                    _MIRAGE_INSTANCE = Mirage(weights=dest_file)
            except Exception:
                pass

        with _STATUS_LOCK:
            _MIRAGE_DOWNLOADING = False
            _MIRAGE_PROGRESS = 100
            _MIRAGE_ERROR = ""
        size_mb = round(os.path.getsize(dest_file) / (1024 * 1024), 1)
        _emit_status({"status": "ready", "progress": 100, "error": "", "size_mb": size_mb})
    else:
        with _STATUS_LOCK:
            _MIRAGE_DOWNLOADING = False
            _MIRAGE_PROGRESS = 0
            _MIRAGE_ERROR = last_error or "Failed to download Mirage model from all mirror sources."
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError:
                pass
        _emit_status({"status": "error", "progress": 0, "error": _MIRAGE_ERROR})


def start_mirage_download(urls=None, progress_callback=None):
    """
    Initiates a background download of the Mirage model (~22 MB) with automatic mirror failover.
    """
    global _MIRAGE_DOWNLOADING
    with _STATUS_LOCK:
        if _MIRAGE_DOWNLOADING:
            return False
        if is_mirage_ready():
            return True
    download_candidates = urls or MIRAGE_DOWNLOAD_URLS
    thread = threading.Thread(target=download_mirage_thread, args=(download_candidates, progress_callback))
    thread.daemon = True
    thread.start()
    return True


def delete_mirage_model():
    """
    Deletes the locally downloaded Mirage model to reclaim storage.
    """
    global _MIRAGE_INSTANCE, _MIRAGE_DOWNLOADING, _MIRAGE_ERROR, _MIRAGE_PROGRESS
    with _MIRAGE_LOCK:
        _MIRAGE_INSTANCE = None
    with _STATUS_LOCK:
        _MIRAGE_DOWNLOADING = False
        _MIRAGE_PROGRESS = 0
        _MIRAGE_ERROR = ""

    dirs_to_clean = [
        MIRAGE_DIR,
        _get_writable_mirage_dir(),
        os.path.join("/tmp", "utgpt_models", "mirage"),
    ]
    for d in dirs_to_clean:
        model_file = os.path.join(d, "mirage.cact")
        temp_file = os.path.join(d, "mirage.cact.tmp")
        for f in (model_file, temp_file):
            if os.path.exists(f):
                try:
                    os.remove(f)
                except OSError:
                    pass

    clear_perception_cache()
    _emit_status({"status": "not_downloaded", "progress": 0, "error": "", "size_mb": 0.0})
    return True


def _get_mirage_instance():
    global _MIRAGE_INSTANCE
    if _MIRAGE_INSTANCE is not None:
        return _MIRAGE_INSTANCE

    # Do not auto-initialize or trigger network downloads if model files are not ready
    if not is_mirage_ready():
        return None

    model_path = get_mirage_model_path()
    lib_path = _find_libcactus()
    if lib_path:
        os.environ["CACTUS_LIB_PATH"] = lib_path

    if Mirage is not None:
        with _MIRAGE_LOCK:
            if _MIRAGE_INSTANCE is None:
                try:
                    _MIRAGE_INSTANCE = Mirage(weights=model_path)
                except Exception:
                    _MIRAGE_INSTANCE = None
    return _MIRAGE_INSTANCE


def set_mirage_instance(instance):
    """
    Sets or overrides the Mirage instance. Used for unit testing and custom runtimes.
    """
    global _MIRAGE_INSTANCE
    with _MIRAGE_LOCK:
        _MIRAGE_INSTANCE = instance


def _bbox_to_position(bbox):
    """
    Converts normalized coordinates [ymin, xmin, ymax, xmax] (0-1000 scale)
    into a human-readable position string.
    """
    try:
        ymin, xmin, ymax, xmax = [float(v) for v in bbox]
        cy = (ymin + ymax) / 2.0
        cx = (xmin + xmax) / 2.0

        if cy < 333:
            v_pos = "top"
        elif cy > 666:
            v_pos = "bottom"
        else:
            v_pos = "center"

        if cx < 333:
            h_pos = "left"
        elif cx > 666:
            h_pos = "right"
        else:
            h_pos = "center"

        if v_pos == "center" and h_pos == "center":
            return "center"
        if v_pos == "center":
            return f"center-{h_pos}"
        if h_pos == "center":
            return f"{v_pos}-center"
        return f"{v_pos}-{h_pos}"
    except Exception:
        return ""


def _format_attributes(attrs):
    """
    Converts attribute dictionary or list to a concise comma-separated string.
    """
    if isinstance(attrs, dict):
        parts = []
        for k, v in attrs.items():
            if v:
                if str(k).lower() in ("color", "material", "shape"):
                    parts.append(str(v))
                else:
                    parts.append(f"{k}: {v}")
        return ", ".join(parts)
    elif isinstance(attrs, (list, tuple)):
        return ", ".join(str(a) for a in attrs if a)
    elif attrs:
        return str(attrs).strip()
    return ""


def format_visual_observation(perception_data):
    """
    Transforms structured perception JSON/dict into a token-efficient visual observation block.
    """
    if not perception_data:
        return ""

    if isinstance(perception_data, str):
        try:
            perception_data = json.loads(perception_data)
        except Exception:
            return f"[Visual Observation]\nScene: {perception_data.strip()}\n[End Visual Observation]"

    if not isinstance(perception_data, dict):
        return f"[Visual Observation]\nScene: {str(perception_data).strip()}\n[End Visual Observation]"

    lines = ["[Visual Observation]"]

    # 1. Primary Subject from reasoning
    reasoning_raw = perception_data.get("reasoning", "")
    primary_subject = ""
    if reasoning_raw and isinstance(reasoning_raw, str):
        r_parts = [p.strip() for p in reasoning_raw.split("|") if p.strip() and not p.strip().startswith("lang:")]
        if r_parts:
            primary_subject = r_parts[0]

    if primary_subject:
        lines.append(f"Primary Subject: {primary_subject}")

    # 2. Scene description
    scene_val = (
        perception_data.get("scene")
        or perception_data.get("scene_description")
        or perception_data.get("description", "")
    )
    scene_text = ""
    if isinstance(scene_val, dict):
        desc = scene_val.get("description", "")
        if desc:
            scene_text = desc.strip()
        else:
            parts = []
            for k, v in scene_val.items():
                if v and isinstance(v, (str, int, float, bool)):
                    parts.append(f"{k}: {v}")
            scene_text = ", ".join(parts)
    elif scene_val:
        scene_text = str(scene_val).strip()

    if scene_text:
        lines.append(f"Scene: {scene_text}")

    # 2. Visible Text (OCR)
    ocr_list = (
        perception_data.get("visible_text")
        or perception_data.get("ocr")
        or perception_data.get("text_reading")
        or perception_data.get("text")
        or []
    )
    if isinstance(ocr_list, list) and ocr_list:
        ocr_lines = []
        for item in ocr_list:
            if isinstance(item, dict):
                text = (
                    item.get("string")
                    or item.get("text")
                    or item.get("content")
                    or ""
                )
                text = str(text).strip() if text is not None else ""
                if not text:
                    continue
                conf = item.get("confidence", item.get("score"))
                if conf is not None:
                    try:
                        conf_val = float(conf)
                        ocr_lines.append(f'- "{text}" (confidence: {conf_val:.2f})')
                    except (ValueError, TypeError):
                        ocr_lines.append(f'- "{text}" (confidence: {conf})')
                else:
                    ocr_lines.append(f'- "{text}"')
            elif isinstance(item, str) and item.strip():
                ocr_lines.append(f'- "{item.strip()}"')

        if ocr_lines:
            lines.append("Visible Text (OCR):")
            lines.extend(ocr_lines)

    # 3. Detected Objects & Regions
    raw_objs = (
        perception_data.get("detected_objects")
        or perception_data.get("objects")
        or perception_data.get("detections")
        or []
    )
    raw_regions = perception_data.get("regions", [])

    all_items = []
    if isinstance(raw_objs, list):
        all_items.extend(raw_objs)
    if isinstance(raw_regions, list):
        all_items.extend(raw_regions)

    id_to_name = {}
    obj_lines = []
    seen_items = set()

    for item in all_items:
        if isinstance(item, dict):
            name = item.get("name", item.get("label", item.get("class", "")))
            name = str(name).strip() if name is not None else ""
            if not name:
                continue
            if "id" in item:
                id_to_name[item["id"]] = name

            raw_attrs = item.get("attributes") or item.get("description")
            attr_str = _format_attributes(raw_attrs)
            pos_str = item.get("position", "")
            if isinstance(pos_str, str):
                pos_str = pos_str.strip()
            elif pos_str is not None:
                pos_str = str(pos_str).strip()
            if not pos_str:
                bbox = item.get("box_2d") or item.get("bbox") or item.get("box")
                if bbox and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                    pos_str = _bbox_to_position(bbox)

            details = []
            if attr_str:
                details.append(attr_str)
            if pos_str:
                details.append(pos_str)

            item_key = (name.lower(), attr_str.lower(), pos_str.lower())
            if item_key not in seen_items:
                seen_items.add(item_key)
                if details:
                    obj_lines.append(f"- {name} ({', '.join(details)})")
                else:
                    obj_lines.append(f"- {name}")
        elif isinstance(item, str) and item.strip():
            clean_name = item.strip()
            if clean_name.lower() not in seen_items:
                seen_items.add(clean_name.lower())
                obj_lines.append(f"- {clean_name}")

    if obj_lines:
        lines.append("Detected Objects:")
        lines.extend(obj_lines)

    # 4. Spatial Relationships
    rel_list = (
        perception_data.get("spatial_relationships")
        or perception_data.get("relationships")
        or perception_data.get("relations")
        or []
    )
    if isinstance(rel_list, list) and rel_list:
        rel_lines = []
        for item in rel_list:
            if isinstance(item, dict):
                raw_subj = item.get("subject", "")
                raw_rel = item.get("relation", item.get("predicate", ""))
                raw_obj = item.get("object", "")

                subj = id_to_name.get(raw_subj, str(raw_subj)).strip()
                rel = str(raw_rel).strip()
                obj = id_to_name.get(raw_obj, str(raw_obj)).strip()

                if subj and rel and obj:
                    rel_lines.append(f"- {subj} {rel} {obj}")
                elif subj and obj:
                    rel_lines.append(f"- {subj} relative to {obj}")
            elif isinstance(item, (list, tuple)) and len(item) == 3:
                s = id_to_name.get(item[0], str(item[0])).strip()
                r = str(item[1]).strip()
                o = id_to_name.get(item[2], str(item[2])).strip()
                rel_lines.append(f"- {s} {r} {o}")
            elif isinstance(item, str) and item.strip():
                clean_item = item.strip().lstrip("- ")
                rel_lines.append(f"- {clean_item}")

        if rel_lines:
            lines.append("Spatial Relationships:")
            lines.extend(rel_lines)

    # 5. Visual Analysis Reasoning
    reasoning = perception_data.get("reasoning", "")
    if reasoning and isinstance(reasoning, str):
        parts = [p.strip() for p in reasoning.split("|") if p.strip() and not p.strip().startswith("lang:")]
        cleaned_parts = []
        for p in parts:
            words = p.split()
            if len(words) > 10 and len(set(words)) < len(words) / 3:
                continue
            if p not in cleaned_parts:
                cleaned_parts.append(p)
        if cleaned_parts:
            lines.append("Visual Analysis: " + "; ".join(cleaned_parts))

    if len(lines) == 1:
        lines.append("Scene: Visual observation contains no discernible objects or text.")

    lines.append("[End Visual Observation]")
    return "\n".join(lines)


def _generate_fallback_perception(image_path):
    """
    Lightweight fallback parser when Cactus Mirage is not available.
    Extracts image dimensions and properties so the pipeline never crashes.
    """
    filename = os.path.basename(image_path)
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    width, height = None, None
    lighting = "ambient"

    if Image is not None:
        try:
            with Image.open(image_path) as img:
                width, height = img.size
                ext = (img.format or ext).lower()
                if ImageStat is not None:
                    try:
                        grayscale = img.convert("L")
                        stat = ImageStat.Stat(grayscale)
                        mean_brightness = stat.mean[0]
                        if mean_brightness > 180:
                            lighting = "bright daylight"
                        elif mean_brightness < 70:
                            lighting = "dim/low light"
                        else:
                            lighting = "balanced ambient"
                    except Exception:
                        pass
        except Exception:
            pass

    size_desc = f"{width}x{height} pixels" if (width and height) else "attached image"
    fmt_desc = f"{ext.upper()}" if ext else "image"
    scene_desc = f"{fmt_desc} photo ({size_desc}, {lighting})"

    objects = []
    if width and height:
        objects.append({
            "name": f"{fmt_desc.lower()} image",
            "attributes": {"format": fmt_desc, "dimensions": f"{width}x{height}"},
            "box_2d": [0, 0, 1000, 1000],
            "position": "center"
        })

    return {
        "scene": {
            "description": scene_desc,
            "environment": "unspecified",
            "lighting": lighting
        },
        "visible_text": [],
        "detected_objects": objects,
        "spatial_relationships": []
    }


def describe_image(image_path):
    """
    Executes visual perception on the given image path using Cactus Mirage if available,
    or falls back gracefully to local image property extraction.
    """
    mirage = _get_mirage_instance()
    if mirage is not None:
        try:
            result = mirage.describe(image_path)
            if isinstance(result, str):
                try:
                    return json.loads(result)
                except Exception:
                    return {"scene": result}
            elif isinstance(result, dict):
                return result
            elif hasattr(result, "to_dict") and callable(result.to_dict):
                return result.to_dict()
            elif hasattr(result, "__dict__"):
                return vars(result)
        except Exception as e:
            sys.stderr.write(f"UTGPT_LOG [ERROR]: Mirage describe failed: {e}\n")
            sys.stderr.flush()

    return _generate_fallback_perception(image_path)


def _compute_file_hash(image_path):
    hasher = hashlib.md5()
    with open(image_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def get_image_perception(image_path, raw=False, vision_enabled=True):
    """
    Coordinates inference, caching (by file mtime / md5 hash), and formatting.
    Returns formatted visual observation block string by default, or raw dict if raw=True.
    """
    if not vision_enabled:
        return {} if raw else ""

    if not image_path or not isinstance(image_path, str):
        return {} if raw else ""

    abs_path = os.path.abspath(image_path)
    if not os.path.exists(abs_path):
        return {} if raw else ""

    if not is_mirage_ready() and _MIRAGE_INSTANCE is None:
        msg = "Mirage vision model (~22 MB) is not downloaded. Download it in Settings to enable visual analysis."
        if raw:
            return {"scene": msg}
        return f"[Visual Observation]\nScene: {msg}\n[End Visual Observation]"

    try:
        mtime = os.path.getmtime(abs_path)
        size = os.path.getsize(abs_path)
    except OSError:
        return {} if raw else ""

    cache_key = (abs_path, mtime, size)

    with _CACHE_LOCK:
        file_hash = _PATH_STAT_CACHE.get(cache_key)
        if file_hash and file_hash in _PERCEPTION_CACHE:
            if raw:
                return _PERCEPTION_RAW_CACHE.get(file_hash, {})
            return _PERCEPTION_CACHE[file_hash]

    try:
        file_hash = _compute_file_hash(abs_path)
    except Exception:
        file_hash = f"{abs_path}:{mtime}:{size}"

    with _CACHE_LOCK:
        if file_hash in _PERCEPTION_CACHE:
            _PATH_STAT_CACHE[cache_key] = file_hash
            if raw:
                return _PERCEPTION_RAW_CACHE.get(file_hash, {})
            return _PERCEPTION_CACHE[file_hash]

    perception_data = describe_image(abs_path)
    formatted = format_visual_observation(perception_data)

    with _CACHE_LOCK:
        _PERCEPTION_CACHE[file_hash] = formatted
        _PERCEPTION_RAW_CACHE[file_hash] = perception_data
        _PATH_STAT_CACHE[cache_key] = file_hash

    if raw:
        return perception_data
    return formatted


def clear_perception_cache():
    """
    Clears in-memory perception caches.
    """
    with _CACHE_LOCK:
        _PERCEPTION_CACHE.clear()
        _PERCEPTION_RAW_CACHE.clear()
        _PATH_STAT_CACHE.clear()


def get_cached_perception_count():
    """
    Returns the number of cached image perception results.
    """
    with _CACHE_LOCK:
        return len(_PERCEPTION_CACHE)
