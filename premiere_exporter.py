"""Export Showrunner productions to native Premiere projects or legacy XMEML."""
from __future__ import annotations

import copy
import importlib
import json
import re
import subprocess
import time
import xml.dom.minidom as minidom
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .prproj_builder import build_prproj_from_xmeml


def _import_showrunner(name: str):
    """Import a module from WanGP's bundled Showrunner plugin regardless of sys.path root."""
    for prefix in ("plugins.showrunner", "showrunner"):
        try:
            return importlib.import_module(f"{prefix}.{name}")
        except ImportError:
            continue
    raise ImportError(f"Could not import Showrunner module '{name}'. Is WanGP Showrunner installed?")


@dataclass
class PremiereExportOptions:
    """Configuration for exporting a Showrunner production for Adobe Premiere Pro."""

    mode: str = "prproj"  # native .prproj, portable native bundle, or legacy bundle/xml
    fps: float | None = None
    include_unused_takes: bool = True
    include_markers: bool = True
    include_subtitles: bool = True
    include_overlays: bool = True
    include_image_motion: bool = True
    local_root: str = ""
    path_replace_from: str = ""
    path_replace_to: str = ""


@dataclass
class _MediaAsset:
    file_id: str
    disk_path: Path
    name: str
    kind: str  # "video", "image", "audio"
    width: int | None = None
    height: int | None = None
    fps: float = 24.0
    duration_s: float = 5.0
    has_audio: bool = False
    channels: int = 2
    sample_rate: int = 48000
    bundle_rel: str = ""
    category: str = "shots"


def _safe_slug(text: str, fallback: str = "production") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(text or "")).strip(" ._")
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:64] or fallback


def resolve_rate(fps_value: float) -> tuple[int, bool, float]:
    """Map an FPS float to FCP7 XMEML (timebase, ntsc, exact_fps)."""
    if abs(fps_value - 23.976) < 0.02 or abs(fps_value - 24000 / 1001) < 0.02:
        return 24, True, 24000.0 / 1001.0
    if abs(fps_value - 29.97) < 0.02 or abs(fps_value - 30000 / 1001) < 0.02:
        return 30, True, 30000.0 / 1001.0
    if abs(fps_value - 59.94) < 0.05 or abs(fps_value - 60000 / 1001) < 0.05:
        return 60, True, 60000.0 / 1001.0
    tb = max(1, int(round(fps_value)))
    return tb, False, float(tb)


def _to_file_url(raw_path: str) -> str:
    """Convert a local, UNC, or relative path into a Premiere-compatible file://localhost/ URL."""
    norm = str(raw_path).replace("\\", "/").strip()
    if norm.startswith("file://"):
        return norm
    # Strip leading slash when concatenating after file://localhost/
    if norm.startswith("/"):
        return "file://localhost/" + quote(norm.lstrip("/"), safe="/:")
    return "file://localhost/" + quote(norm.lstrip("./"), safe="/:")


def _apply_path_override(disk_path: Path, options: PremiereExportOptions) -> str:
    """Apply optional path-prefix replacement for XML-only exports across mounted shares."""
    full = disk_path.resolve().as_posix()
    src = options.path_replace_from.replace("\\", "/").rstrip("/")
    dst = options.path_replace_to.replace("\\", "/").rstrip("/")
    if src and dst and full.startswith(src):
        return dst + full[len(src):]
    return full


def _probe_audio_stream(path: Path, media_mod) -> tuple[int, int]:
    """Return (channels, sample_rate) for an audio-bearing file, defaulting safely to (2, 48000)."""
    try:
        out = subprocess.run(
            [
                media_mod.ffprobe(),
                "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=channels,sample_rate",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            check=True,
            timeout=10,
        ).stdout
        streams = json.loads(out or b"{}").get("streams", [])
        if streams:
            ch = max(1, min(2, int(streams[0].get("channels") or 2)))
            sr = int(streams[0].get("sample_rate") or 48000)
            return ch, sr
    except Exception:
        pass
    return 2, 48000


class _MediaRegistry:
    """Deduplicate physical media files into canonical FCP7 <file id='...'> definitions."""

    def __init__(self, options: PremiereExportOptions, media_mod, default_fps: float, default_size: tuple[int, int]):
        self.options = options
        self.media_mod = media_mod
        self.default_fps = default_fps
        self.default_size = default_size
        self._by_path: dict[Path, _MediaAsset] = {}
        self._used_bundle_paths: set[str] = set()
        self._counter = 0

    def register(
        self,
        path: Path,
        category: str = "shots",
        *,
        hint: dict[str, Any] | None = None,
    ) -> _MediaAsset:
        resolved = path.resolve()
        if resolved in self._by_path:
            return self._by_path[resolved]

        self._counter += 1
        file_id = f"file-{self._counter}"
        hint = hint or {}
        kind = hint.get("kind") or self.media_mod.kind_of(resolved) or "video"

        width = hint.get("width")
        height = hint.get("height")
        fps = float(hint.get("fps") or self.default_fps or 24.0)
        duration_s = float(hint.get("length") or hint.get("duration_s") or 0.0)
        has_audio = hint.get("has_audio")

        if (kind != "image" and (duration_s <= 0.0 or has_audio is None)) or (kind != "audio" and (not width or not height)):
            try:
                probed = self.media_mod.probe(resolved)
                kind = probed.get("kind") or kind
                width = width or probed.get("width")
                height = height or probed.get("height")
                if probed.get("fps"):
                    fps = float(probed["fps"])
                if probed.get("duration_s"):
                    duration_s = float(probed["duration_s"])
                if has_audio is None:
                    has_audio = bool(probed.get("has_audio"))
            except Exception:
                pass

        if kind == "image":
            width = int(width or self.default_size[0])
            height = int(height or self.default_size[1])
            duration_s = max(duration_s, 3600.0)
            has_audio = False
        elif kind == "audio":
            duration_s = max(duration_s, 1.0)
            has_audio = True
        else:
            width = int(width or self.default_size[0])
            height = int(height or self.default_size[1])
            duration_s = max(duration_s, 0.1)
            has_audio = bool(has_audio)

        channels, sample_rate = (2, 48000)
        if has_audio and resolved.is_file():
            channels, sample_rate = _probe_audio_stream(resolved, self.media_mod)

        # Unique relative path inside the ZIP bundle
        stem = _safe_slug(resolved.stem, "media")
        suffix = resolved.suffix.lower() or ".bin"
        candidate = f"media/{category}/{stem}{suffix}"
        dup = 1
        while candidate in self._used_bundle_paths:
            dup += 1
            candidate = f"media/{category}/{stem}_{dup}{suffix}"
        self._used_bundle_paths.add(candidate)

        asset = _MediaAsset(
            file_id=file_id,
            disk_path=resolved,
            name=resolved.name,
            kind=kind,
            width=width,
            height=height,
            fps=fps,
            duration_s=duration_s,
            has_audio=has_audio,
            channels=channels,
            sample_rate=sample_rate,
            bundle_rel=candidate,
            category=category,
        )
        self._by_path[resolved] = asset
        return asset

    def pathurl_for(self, asset: _MediaAsset) -> str:
        if self.options.mode == "bundle":
            root = self.options.local_root.replace("\\", "/").strip().rstrip("/")
            if root:
                return _to_file_url(f"{root}/{asset.bundle_rel}")
            return _to_file_url(asset.bundle_rel)
        return _to_file_url(_apply_path_override(asset.disk_path, self.options))

    @property
    def assets(self) -> list[_MediaAsset]:
        return list(self._by_path.values())


def _sub(parent: ET.Element, tag: str, text: Any = None, **attrib: str) -> ET.Element:
    elem = ET.SubElement(parent, tag, attrib)
    if text is not None:
        elem.text = str(text)
    return elem


def _add_rate(parent: ET.Element, timebase: int, ntsc: bool) -> ET.Element:
    rate = _sub(parent, "rate")
    _sub(rate, "timebase", timebase)
    _sub(rate, "ntsc", "TRUE" if ntsc else "FALSE")
    return rate


def _add_file_ref(parent: ET.Element, asset: _MediaAsset, defined_files: set[str], registry: _MediaRegistry, seq_tb: int, seq_ntsc: bool, seq_fps: float) -> None:
    if asset.file_id in defined_files:
        _sub(parent, "file", id=asset.file_id)
        return
    defined_files.add(asset.file_id)
    file_el = _sub(parent, "file", id=asset.file_id)
    _sub(file_el, "name", asset.name)
    _sub(file_el, "pathurl", registry.pathurl_for(asset))

    if asset.kind == "image":
        _add_rate(file_el, seq_tb, seq_ntsc)
        _sub(file_el, "duration", max(1, int(round(asset.duration_s * seq_fps))))
    else:
        tb, ntsc, exact_fps = resolve_rate(asset.fps if asset.kind == "video" else seq_fps)
        _add_rate(file_el, tb, ntsc)
        _sub(file_el, "duration", max(1, int(round(asset.duration_s * exact_fps))))

    media_el = _sub(file_el, "media")
    if asset.kind in ("video", "image"):
        v = _sub(media_el, "video")
        if asset.kind == "image":
            _sub(v, "duration", max(1, int(round(asset.duration_s * seq_fps))))
        else:
            tb, ntsc, exact_fps = resolve_rate(asset.fps)
            _sub(v, "duration", max(1, int(round(asset.duration_s * exact_fps))))
        sc = _sub(v, "samplecharacteristics")
        if asset.kind == "image":
            _add_rate(sc, seq_tb, seq_ntsc)
        else:
            tb, ntsc, _ = resolve_rate(asset.fps)
            _add_rate(sc, tb, ntsc)
        _sub(sc, "width", asset.width or 1280)
        _sub(sc, "height", asset.height or 720)
        _sub(sc, "anamorphic", "FALSE")
        _sub(sc, "pixelaspectratio", "square")
        _sub(sc, "fielddominance", "none")

    if asset.has_audio:
        a = _sub(media_el, "audio")
        sc = _sub(a, "samplecharacteristics")
        _sub(sc, "depth", 16)
        _sub(sc, "samplerate", asset.sample_rate)
        _sub(a, "channelcount", asset.channels)


def _add_marker(parent: ET.Element, name: str, comment: str, in_frame: int, out_frame: int | None = None) -> None:
    marker = _sub(parent, "marker")
    _sub(marker, "name", name[:120])
    _sub(marker, "comment", comment[:2000])
    _sub(marker, "in", max(0, in_frame))
    _sub(marker, "out", -1 if out_frame is None else max(in_frame, out_frame))


def _add_opacity_filter(clipitem: ET.Element, duration_frames: int, fade_in_frames: int, fade_out_frames: int, clip_in_frame: int = 0) -> None:
    if fade_in_frames <= 0 and fade_out_frames <= 0:
        return
    flt = _sub(clipitem, "filter")
    eff = _sub(flt, "effect")
    _sub(eff, "name", "Opacity")
    _sub(eff, "effectid", "opacity")
    _sub(eff, "effectcategory", "motion")
    _sub(eff, "effecttype", "motion")
    _sub(eff, "mediatype", "video")
    param = _sub(eff, "parameter")
    _sub(param, "parameterid", "opacity")
    _sub(param, "name", "Opacity")
    _sub(param, "valuemin", 0)
    _sub(param, "valuemax", 100)
    _sub(param, "value", 100)

    kfs: list[tuple[int, float]] = []
    end_frame = clip_in_frame + duration_frames
    if fade_in_frames > 0:
        kfs.append((clip_in_frame, 0.0))
        kfs.append((clip_in_frame + fade_in_frames, 100.0))
    else:
        kfs.append((clip_in_frame, 100.0))
    if fade_out_frames > 0:
        fade_start = max(kfs[-1][0], end_frame - fade_out_frames)
        if fade_start > kfs[-1][0]:
            kfs.append((fade_start, 100.0))
        kfs.append((end_frame, 0.0))

    for when, val in kfs:
        kf = _sub(param, "keyframe")
        _sub(kf, "when", when)
        _sub(kf, "value", f"{val:g}")


def _add_scale_motion_filter(clipitem: ET.Element, duration_frames: int, start_scale: float = 100.0, end_scale: float = 106.0, clip_in_frame: int = 0) -> None:
    flt = _sub(clipitem, "filter")
    eff = _sub(flt, "effect")
    _sub(eff, "name", "Basic Motion")
    _sub(eff, "effectid", "basic")
    _sub(eff, "effectcategory", "motion")
    _sub(eff, "effecttype", "motion")
    _sub(eff, "mediatype", "video")
    param = _sub(eff, "parameter")
    _sub(param, "parameterid", "scale")
    _sub(param, "name", "Scale")
    _sub(param, "valuemin", 0)
    _sub(param, "valuemax", 1000)
    _sub(param, "value", f"{start_scale:g}")
    for when, val in ((clip_in_frame, start_scale), (clip_in_frame + max(1, duration_frames), end_scale)):
        kf = _sub(param, "keyframe")
        _sub(kf, "when", when)
        _sub(kf, "value", f"{val:g}")


def _add_speed_filter(clipitem: ET.Element, speed: float) -> None:
    if abs(speed - 1.0) <= 1e-4:
        return
    flt = _sub(clipitem, "filter")
    eff = _sub(flt, "effect")
    _sub(eff, "name", "Time Remap")
    _sub(eff, "effectid", "timeremap")
    _sub(eff, "effectcategory", "motion")
    _sub(eff, "effecttype", "motion")
    _sub(eff, "mediatype", "video")

    p_var = _sub(eff, "parameter")
    _sub(p_var, "parameterid", "variablespeed")
    _sub(p_var, "name", "variablespeed")
    _sub(p_var, "valuemin", 0)
    _sub(p_var, "valuemax", 1)
    _sub(p_var, "value", 0)

    p_spd = _sub(eff, "parameter")
    _sub(p_spd, "parameterid", "speed")
    _sub(p_spd, "name", "speed")
    _sub(p_spd, "valuemin", -100000)
    _sub(p_spd, "valuemax", 100000)
    _sub(p_spd, "value", f"{speed * 100.0:.3f}".rstrip("0").rstrip("."))


def _add_audio_levels_filter(clipitem: ET.Element, level: float, duration_frames: int, fade_in_frames: int = 0, fade_out_frames: int = 0, clip_in_frame: int = 0) -> None:
    if abs(level - 1.0) <= 1e-4 and fade_in_frames <= 0 and fade_out_frames <= 0:
        return
    flt = _sub(clipitem, "filter")
    eff = _sub(flt, "effect")
    _sub(eff, "name", "Audio Levels")
    _sub(eff, "effectid", "audiolevels")
    _sub(eff, "effectcategory", "audiolevels")
    _sub(eff, "effecttype", "audiolevels")
    _sub(eff, "mediatype", "audio")
    param = _sub(eff, "parameter")
    _sub(param, "parameterid", "level")
    _sub(param, "name", "Level")
    _sub(param, "valuemin", 0)
    _sub(param, "valuemax", 3.98107)
    _sub(param, "value", f"{level:.4f}")

    if fade_in_frames > 0 or fade_out_frames > 0:
        end_frame = clip_in_frame + duration_frames
        kfs: list[tuple[int, float]] = []
        if fade_in_frames > 0:
            kfs.append((clip_in_frame, 0.0))
            kfs.append((clip_in_frame + fade_in_frames, level))
        else:
            kfs.append((clip_in_frame, level))
        if fade_out_frames > 0:
            fade_start = max(kfs[-1][0], end_frame - fade_out_frames)
            if fade_start > kfs[-1][0]:
                kfs.append((fade_start, level))
            kfs.append((end_frame, 0.0))
        for when, val in kfs:
            kf = _sub(param, "keyframe")
            _sub(kf, "when", when)
            _sub(kf, "value", f"{val:.4f}")


def _add_link(clipitem: ET.Element, link_id: str, mediatype: str, trackindex: int, clipindex: int) -> None:
    link = _sub(clipitem, "link")
    _sub(link, "linkclipref", link_id)
    _sub(link, "mediatype", mediatype)
    _sub(link, "trackindex", trackindex)
    _sub(link, "clipindex", clipindex)


def _transition_meta(trans_type: str) -> tuple[str, str]:
    return {
        "crossfade": ("Cross Dissolve", "Cross Dissolve"),
        "fade_black": ("Dip to Black", "Dip to Black"),
        "fade_white": ("Dip to White", "Dip to White"),
    }.get(trans_type, ("Cross Dissolve", "Cross Dissolve"))


def _build_subtitles(doc: dict[str, Any], clips: list[dict[str, Any]], offsets: list[float], total: float, resolve: Callable[[str], Path | None], assemble_mod, sr_model) -> list[tuple[str, str]]:
    """Build (filename, srt_text) tuples matching Showrunner's assemble subtitle logic."""
    result: list[tuple[str, str]] = []
    sub_items = [item for item in doc["edit"].get("subtitles", []) if item.get("path") and (p := resolve(item["path"])) is not None and p.is_file()]
    song_driven = bool(doc["brief"].get("song")) and doc["edit"].get("audio_mode") != "clips"
    if sub_items:
        places = sr_model.cut_places(doc) if not song_driven else None
        for idx, item in enumerate(sub_items):
            src_path = resolve(item["path"])
            text = src_path.read_text(encoding="utf-8", errors="replace")
            if places is not None and item.get("cut") and item["cut"] != places:
                text = assemble_mod._srt(assemble_mod.recut_cues(assemble_mod._srt_cues(text), item["cut"], places))
            lang = item.get("language") or "und"
            stem = _safe_slug(src_path.stem, f"subtitles_{idx + 1}")
            result.append((f"{stem}_{lang}.srt", text))
        return result

    lyrics_off = sr_model.on_the_song(doc) and not doc["edit"].get("song_subtitles")
    if not lyrics_off and any(clip["dialogue"] for clip in clips):
        sung = sr_model.checked_lyrics(doc) if sr_model.on_the_song(doc) else None
        srt_text = assemble_mod.dialogue_srt(clips, offsets, resolve) if sung is None else assemble_mod.sung_srt(sung, float(doc["edit"].get("song_start_s") or 0.0), total)
        if srt_text.strip():
            lang = assemble_mod.LANGUAGES.get(str(doc["brief"].get("language") or "en")[:2].lower(), "und")
            result.append((f"{_safe_slug(doc['title'])}_{lang}.srt", srt_text))
    return result


def _pack_non_overlapping(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Greedily pack timeline items into non-overlapping tracks."""
    tracks: list[list[dict[str, Any]]] = []
    for item in sorted(items, key=lambda x: (x["start_frame"], x["end_frame"])):
        placed = False
        for track in tracks:
            if track[-1]["end_frame"] <= item["start_frame"]:
                track.append(item)
                placed = True
                break
        if not placed:
            tracks.append([item])
    return tracks


def _render_xml(root: ET.Element) -> str:
    rough = ET.tostring(root, encoding="utf-8")
    parsed = minidom.parseString(rough)
    pretty = parsed.toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    # Insert standard FCP7 XML DOCTYPE right after XML declaration
    lines = pretty.splitlines()
    if lines and lines[0].startswith("<?xml"):
        lines.insert(1, "<!DOCTYPE xmeml>")
    return "\n".join(line for line in lines if line.strip()) + "\n"


def build_premiere_xml(
    doc: dict[str, Any],
    resolve: Callable[[str | None], Path | None],
    options: PremiereExportOptions | None = None,
) -> tuple[str, dict[str, Any], _MediaRegistry, list[tuple[str, str]]]:
    """Generate an FCP7 XMEML v4 XML string, summary stats, media registry, and SRT files for a Showrunner production."""
    options = options or PremiereExportOptions()
    assemble_mod = _import_showrunner("assemble")
    media_mod = _import_showrunner("media")
    sr_model = _import_showrunner("production")

    doc = sr_model.normalize(copy.deepcopy(doc))
    layout = assemble_mod.plan(doc, resolve)
    raw_clips = layout["clips"]
    if not raw_clips:
        raise ValueError("The edit has no shot with a take yet.")

    width, height, auto_fps = assemble_mod._canvas(doc, raw_clips)
    target_fps = float(options.fps) if options.fps else float(auto_fps or 24.0)
    seq_tb, seq_ntsc, seq_fps = resolve_rate(target_fps)

    # Frame-quantized clip spans & offsets identical to assemble.py
    clips = assemble_mod._in_frames(raw_clips, seq_fps)
    offsets, overlaps, total_s = assemble_mod._places(clips)
    total_frames = max(1, int(round(total_s * seq_fps)))

    if doc["edit"].get("level_voices") and doc["brief"].get("voices_from_model"):
        try:
            assemble_mod._level_voices(doc, clips)
        except Exception:
            pass

    registry = _MediaRegistry(options, media_mod, seq_fps, (width, height))
    shots_by_id = {s["id"]: (idx + 1, s) for idx, s in enumerate(doc["shots"])}

    # Pre-register main sequence video/image assets
    shot_assets: list[_MediaAsset] = []
    for clip in clips:
        asset = registry.register(Path(clip["path"]), "shots", hint=clip)
        shot_assets.append(asset)

    # Compute exact V1 timeline layout with handles for centered transitions
    v1_entries: list[dict[str, Any]] = []
    for idx, (clip, asset) in enumerate(zip(clips, shot_assets)):
        tl_start = int(round(offsets[idx] * seq_fps))
        tl_end = tl_start + int(clip["frames"])
        src_base_s = float(clip.get("seek") or 0.0) + float(clip["start"])
        speed = float(clip["speed"] or 1.0)
        src_in = max(0, int(round(src_base_s * seq_fps)))
        src_out = src_in + max(1, int(round((tl_end - tl_start) * speed)))
        file_dur_seq_frames = max(src_out, int(round(asset.duration_s * seq_fps)))
        v1_entries.append({
            "idx": idx,
            "clip": clip,
            "asset": asset,
            "tl_start": tl_start,
            "tl_end": tl_end,
            "vis_start": tl_start,
            "vis_end": tl_end,
            "src_in": src_in,
            "src_out": min(src_out, file_dur_seq_frames),
            "file_dur_frames": file_dur_seq_frames,
            "speed": speed,
            "incoming_trans": None,
            "outgoing_trans": None,
        })

    transitions_count = 0
    for idx in range(1, len(v1_entries)):
        overlap_s = overlaps[idx]
        if overlap_s <= 0.04:
            continue
        prev_e = v1_entries[idx - 1]
        curr_e = v1_entries[idx]
        trans_frames = max(2, int(round(overlap_s * seq_fps)))
        trans_start = curr_e["tl_start"]
        trans_end = min(prev_e["tl_end"], trans_start + trans_frames)
        trans_frames = trans_end - trans_start
        if trans_frames < 2:
            continue

        left_half = trans_frames // 2
        cut_frame = trans_start + left_half
        trans_type = curr_e["clip"]["transition"].get("type", "crossfade")

        # Keep V1 visible boundaries aligned at cut_frame while reserving source handles
        prev_e["vis_end"] = cut_frame
        curr_e["vis_start"] = cut_frame
        curr_e["src_in"] = min(curr_e["src_in"] + int(round(left_half * curr_e["speed"])), max(0, curr_e["src_out"] - 1))
        prev_e["src_out"] = max(prev_e["src_in"] + 1, min(prev_e["src_out"], prev_e["src_in"] + int(round((cut_frame - prev_e["tl_start"]) * prev_e["speed"]))))

        trans_info = {"start": trans_start, "end": trans_end, "type": trans_type}
        prev_e["outgoing_trans"] = trans_info
        curr_e["incoming_trans"] = trans_info
        transitions_count += 1

    # Build XML tree
    xmeml = ET.Element("xmeml", version="4")
    project = _sub(xmeml, "project")
    _sub(project, "name", doc["title"])
    proj_children = _sub(project, "children")

    sequence = _sub(proj_children, "sequence", id="sequence-1")
    _sub(sequence, "name", doc["title"])
    _sub(sequence, "duration", total_frames)
    _add_rate(sequence, seq_tb, seq_ntsc)

    tc = _sub(sequence, "timecode")
    _add_rate(tc, seq_tb, seq_ntsc)
    _sub(tc, "string", "00:00:00:00")
    _sub(tc, "frame", 0)
    _sub(tc, "displayformat", "DF" if seq_ntsc else "NDF")

    seq_media = _sub(sequence, "media")
    video_el = _sub(seq_media, "video")
    v_format = _sub(video_el, "format")
    v_sc = _sub(v_format, "samplecharacteristics")
    _add_rate(v_sc, seq_tb, seq_ntsc)
    _sub(v_sc, "width", width)
    _sub(v_sc, "height", height)
    _sub(v_sc, "anamorphic", "FALSE")
    _sub(v_sc, "pixelaspectratio", "square")
    _sub(v_sc, "fielddominance", "none")

    defined_files: set[str] = set()
    clip_counter = 0

    def next_clip_id(prefix: str) -> str:
        nonlocal clip_counter
        clip_counter += 1
        return f"{prefix}-{clip_counter}"

    # --- Video Track 1: Main Edit ---
    v1_track = _sub(video_el, "track")
    _sub(v1_track, "enabled", "TRUE")
    _sub(v1_track, "locked", "FALSE")

    v1_clip_ids: list[str] = []
    markers_count = 0

    for idx, entry in enumerate(v1_entries):
        clip = entry["clip"]
        asset = entry["asset"]
        shot_num, shot_doc = shots_by_id.get(clip["shot"], (idx + 1, {}))
        cid = next_clip_id("vclip")
        v1_clip_ids.append(cid)

        c_el = _sub(v1_track, "clipitem", id=cid)
        label = f"{shot_num:02d}_{shot_doc.get('title') or clip['shot']}"
        _sub(c_el, "name", label)
        _sub(c_el, "enabled", "TRUE")
        _sub(c_el, "duration", entry["file_dur_frames"])
        _add_rate(c_el, seq_tb, seq_ntsc)
        _sub(c_el, "start", -1 if entry["incoming_trans"] else entry["vis_start"])
        _sub(c_el, "end", -1 if entry["outgoing_trans"] else entry["vis_end"])
        _sub(c_el, "in", entry["src_in"])
        _sub(c_el, "out", entry["src_out"])
        _add_file_ref(c_el, asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)

        _add_speed_filter(c_el, entry["speed"])
        if asset.kind == "image" and options.include_image_motion:
            _add_scale_motion_filter(c_el, entry["vis_end"] - entry["vis_start"], 100.0, 106.0, entry["src_in"])

        if options.include_markers:
            comment_parts = []
            if shot_doc.get("section"):
                comment_parts.append(f"Section: {shot_doc['section']}")
            if shot_doc.get("intent"):
                comment_parts.append(f"Intent: {shot_doc['intent']}")
            dialogue_lines = [d.get("line", "").strip() for d in (clip.get("dialogue") or []) if d.get("line", "").strip()]
            if dialogue_lines:
                comment_parts.append("Dialogue: " + " / ".join(dialogue_lines))
            if shot_doc.get("notes"):
                comment_parts.append(f"Notes: {shot_doc['notes']}")
            _add_marker(c_el, f"Shot {shot_num}: {shot_doc.get('title') or clip['shot']}", "\n".join(comment_parts), entry["src_in"])
            _add_marker(sequence, f"Shot {shot_num}: {shot_doc.get('title') or clip['shot']}", "\n".join(comment_parts), entry["tl_start"])
            markers_count += 1

        if entry["outgoing_trans"]:
            tr = entry["outgoing_trans"]
            t_name, t_eff_id = _transition_meta(tr["type"])
            t_el = _sub(v1_track, "transitionitem")
            _sub(t_el, "name", t_name)
            _sub(t_el, "start", tr["start"])
            _sub(t_el, "end", tr["end"])
            _sub(t_el, "alignment", "center")
            _add_rate(t_el, seq_tb, seq_ntsc)
            eff = _sub(t_el, "effect")
            _sub(eff, "name", t_name)
            _sub(eff, "effectid", t_eff_id)
            _sub(eff, "effectcategory", "Dissolve")
            _sub(eff, "effecttype", "transition")
            _sub(eff, "mediatype", "video")

    # --- Video Tracks V2+: Overlays ---
    overlays_count = 0
    overlay_tracks_count = 0
    if options.include_overlays:
        overlay_items: list[dict[str, Any]] = []
        for ov in doc["edit"].get("overlays", []):
            ov_path = resolve(ov.get("path"))
            if ov_path is None or not ov_path.is_file():
                continue
            start_s = float(ov.get("start_s") or 0.0)
            end_s = min(float(ov.get("end_s") or 0.0), total_s)
            closes = ov.get("style") == "end_card" and (total_s - end_s) < assemble_mod.END_CARD_GAP
            if closes:
                end_s = total_s
            if end_s - start_s < 0.05:
                continue
            fade_s = min(float(ov.get("fade_s") or 0.0), (end_s - start_s) if closes else (end_s - start_s) / 3.0)
            s_frame = max(0, int(round(start_s * seq_fps)))
            e_frame = max(s_frame + 1, int(round(end_s * seq_fps)))
            asset = registry.register(ov_path, "overlays", hint={"kind": "image", "width": width, "height": height})
            overlay_items.append({
                "overlay": ov,
                "asset": asset,
                "start_frame": s_frame,
                "end_frame": e_frame,
                "fade_in_frames": int(round(fade_s * seq_fps)) if fade_s > 0.01 else 0,
                "fade_out_frames": 0 if closes else (int(round(fade_s * seq_fps)) if fade_s > 0.01 else 0),
            })
            overlays_count += 1

        packed_overlays = _pack_non_overlapping(overlay_items)
        overlay_tracks_count = len(packed_overlays)
        for track_items in packed_overlays:
            ov_track = _sub(video_el, "track")
            _sub(ov_track, "enabled", "TRUE")
            _sub(ov_track, "locked", "FALSE")
            for item in track_items:
                ov = item["overlay"]
                asset = item["asset"]
                dur = item["end_frame"] - item["start_frame"]
                file_dur = max(dur, int(round(asset.duration_s * seq_fps)))
                c_el = _sub(ov_track, "clipitem", id=next_clip_id("ovclip"))
                _sub(c_el, "name", ov.get("text") or ov.get("style") or asset.name)
                _sub(c_el, "enabled", "TRUE")
                _sub(c_el, "duration", file_dur)
                _add_rate(c_el, seq_tb, seq_ntsc)
                _sub(c_el, "start", item["start_frame"])
                _sub(c_el, "end", item["end_frame"])
                _sub(c_el, "in", 0)
                _sub(c_el, "out", dur)
                _add_file_ref(c_el, asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)
                _add_opacity_filter(c_el, dur, item["fade_in_frames"], item["fade_out_frames"], 0)

    # --- Audio Tracks ---
    audio_el = _sub(seq_media, "audio")
    _sub(audio_el, "numchannels", 2)
    a_format = _sub(audio_el, "format")
    a_sc = _sub(a_format, "samplecharacteristics")
    _sub(a_sc, "depth", 16)
    _sub(a_sc, "samplerate", 48000)

    audio_mode = doc["edit"].get("audio_mode", "clips")
    song_rel = doc["brief"].get("song")
    song_path = resolve(song_rel) if song_rel else None
    has_song = song_path is not None and song_path.is_file()
    audio_tracks_count = 0

    # A1: Shot sound (clips or mix mode)
    a1_entries: list[dict[str, Any]] = []
    if audio_mode in ("clips", "mix"):
        # Handle remake contiguous source stretches when applicable
        if doc.get("remake") and doc["brief"].get("source") and (src_path := resolve(doc["brief"]["source"])) is not None and src_path.is_file():
            stretches = assemble_mod._source_stretches(clips, offsets)
            if stretches:
                src_asset = registry.register(src_path, "audio", hint={"kind": "audio"})
                for st in stretches:
                    s_frame = max(0, int(round(st["offset"] * seq_fps)))
                    span_f = max(1, int(round((st["end"] - st["start"]) * seq_fps)))
                    in_f = max(0, int(round(st["start"] * seq_fps)))
                    a1_entries.append({
                        "name": f"Source ({src_path.name})",
                        "asset": src_asset,
                        "start": s_frame,
                        "end": s_frame + span_f,
                        "in": in_f,
                        "out": in_f + span_f,
                        "level": 1.0,
                        "fade_in": 0,
                        "fade_out": 0,
                        "link_v_idx": None,
                    })

        for idx, entry in enumerate(v1_entries):
            clip = entry["clip"]
            if clip.get("sound_at") is not None and entry["speed"] == 1.0:
                continue  # covered by source stretch
            if clip["kind"] != "video" or not clip["has_audio"] or not clip["sound"]:
                continue
            if audio_mode == "mix" and clip["sung"] and has_song:
                continue
            asset = entry["asset"]
            # Keep A1 strictly non-overlapping across transitions using vis_start..vis_end
            vis_dur = max(1, entry["vis_end"] - entry["vis_start"])
            gain_db = float(clip.get("voice_gain_db") or 0.0)
            level = 10.0 ** (gain_db / 20.0)
            a1_entries.append({
                "name": f"Audio: {asset.name}",
                "asset": asset,
                "start": entry["vis_start"],
                "end": entry["vis_end"],
                "in": entry["src_in"],
                "out": min(entry["file_dur_frames"], entry["src_in"] + int(round(vis_dur * entry["speed"]))),
                "level": level,
                "fade_in": 0,
                "fade_out": 0,
                "link_v_idx": idx if entry["speed"] == 1.0 else None,
            })

    if a1_entries:
        audio_tracks_count += 1
        a1_track = _sub(audio_el, "track")
        _sub(a1_track, "enabled", "TRUE")
        _sub(a1_track, "locked", "FALSE")
        # Ensure non-overlapping ordering on A1
        a1_entries.sort(key=lambda x: (x["start"], x["end"]))
        v1_nodes = v1_track.findall("clipitem")
        last_a1_end = 0
        emitted_a1 = 0
        for ae in a1_entries:
            if ae["start"] < last_a1_end:
                ae["start"] = last_a1_end
            if ae["end"] <= ae["start"]:
                continue
            last_a1_end = ae["end"]
            emitted_a1 += 1
            ac_id = next_clip_id("aclip")
            ac_el = _sub(a1_track, "clipitem", id=ac_id)
            asset = ae["asset"]
            _sub(ac_el, "name", ae["name"])
            _sub(ac_el, "enabled", "TRUE")
            _sub(ac_el, "duration", max(ae["out"], int(round(asset.duration_s * seq_fps))))
            _add_rate(ac_el, seq_tb, seq_ntsc)
            _sub(ac_el, "start", ae["start"])
            _sub(ac_el, "end", ae["end"])
            _sub(ac_el, "in", ae["in"])
            _sub(ac_el, "out", ae["out"])
            _add_file_ref(ac_el, asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)
            st = _sub(ac_el, "sourcetrack")
            _sub(st, "mediatype", "audio")
            _sub(st, "trackindex", 1)
            _add_audio_levels_filter(ac_el, ae["level"], ae["end"] - ae["start"], ae["fade_in"], ae["fade_out"], ae["in"])

            if ae["link_v_idx"] is not None:
                v_idx = ae["link_v_idx"]
                v_id = v1_clip_ids[v_idx]
                v_node = v1_nodes[v_idx]
                _add_link(v_node, v_id, "video", 1, v_idx + 1)
                _add_link(v_node, ac_id, "audio", audio_tracks_count, emitted_a1)
                _add_link(ac_el, v_id, "video", 1, v_idx + 1)
                _add_link(ac_el, ac_id, "audio", audio_tracks_count, emitted_a1)

    # A2: Song (song or mix mode)
    if audio_mode in ("song", "mix") and has_song:
        audio_tracks_count += 1
        song_asset = registry.register(song_path, "audio", hint={"kind": "audio"})
        song_start_s = float(doc["edit"].get("song_start_s") or 0.0)
        song_in = max(0, int(round(song_start_s * seq_fps)))
        song_file_frames = max(1, int(round(song_asset.duration_s * seq_fps)))
        play_frames = min(total_frames, max(1, song_file_frames - song_in))
        fade_s = min(2.0, total_s / 4.0) if (song_start_s + total_s) < (song_asset.duration_s - 0.05) else 0.0
        fade_out_f = int(round(fade_s * seq_fps)) if fade_s > 0.01 else 0
        song_level = 1.0 if audio_mode == "song" else 0.5

        a_song_track = _sub(audio_el, "track")
        _sub(a_song_track, "enabled", "TRUE")
        _sub(a_song_track, "locked", "FALSE")
        ac_el = _sub(a_song_track, "clipitem", id=next_clip_id("asong"))
        _sub(ac_el, "name", song_asset.name)
        _sub(ac_el, "enabled", "TRUE")
        _sub(ac_el, "duration", song_file_frames)
        _add_rate(ac_el, seq_tb, seq_ntsc)
        _sub(ac_el, "start", 0)
        _sub(ac_el, "end", play_frames)
        _sub(ac_el, "in", song_in)
        _sub(ac_el, "out", song_in + play_frames)
        _add_file_ref(ac_el, song_asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)
        st = _sub(ac_el, "sourcetrack")
        _sub(st, "mediatype", "audio")
        _sub(st, "trackindex", 1)
        _add_audio_levels_filter(ac_el, song_level, play_frames, 0, fade_out_f, song_in)

    # A3+: Extra audio_tracks (narration, score, detached shot audio, SFX)
    extra_audio_items: list[dict[str, Any]] = []
    for tr in doc["edit"].get("audio_tracks", []):
        tr_path = resolve(tr.get("path"))
        if tr_path is None or not tr_path.is_file():
            continue
        asset = registry.register(tr_path, "audio", hint={"kind": "audio"})
        start_s = float(tr.get("start_s") or 0.0)
        in_s = max(0.0, float(tr.get("in_s") or 0.0))
        out_s = float(tr["out_s"]) if tr.get("out_s") is not None else asset.duration_s
        span_s = max(0.05, out_s - in_s)
        s_frame = max(0, int(round(start_s * seq_fps)))
        dur_frames = max(1, int(round(span_s * seq_fps)))
        in_frame = int(round(in_s * seq_fps))
        file_frames = max(in_frame + dur_frames, int(round(asset.duration_s * seq_fps)))
        gain_db = float(tr.get("gain_db") or 0.0)
        extra_audio_items.append({
            "track": tr,
            "asset": asset,
            "start_frame": s_frame,
            "end_frame": s_frame + dur_frames,
            "in_frame": in_frame,
            "out_frame": min(file_frames, in_frame + dur_frames),
            "file_frames": file_frames,
            "level": 10.0 ** (gain_db / 20.0),
            "fade_in_frames": int(round(float(tr.get("fade_in_s") or 0.0) * seq_fps)),
            "fade_out_frames": int(round(float(tr.get("fade_out_s") or 0.0) * seq_fps)),
        })

    for lane_items in _pack_non_overlapping(extra_audio_items):
        audio_tracks_count += 1
        a_track = _sub(audio_el, "track")
        _sub(a_track, "enabled", "TRUE")
        _sub(a_track, "locked", "FALSE")
        for item in lane_items:
            tr = item["track"]
            asset = item["asset"]
            ac_el = _sub(a_track, "clipitem", id=next_clip_id("atrack"))
            _sub(ac_el, "name", tr.get("name") or asset.name)
            _sub(ac_el, "enabled", "TRUE")
            _sub(ac_el, "duration", item["file_frames"])
            _add_rate(ac_el, seq_tb, seq_ntsc)
            _sub(ac_el, "start", item["start_frame"])
            _sub(ac_el, "end", item["end_frame"])
            _sub(ac_el, "in", item["in_frame"])
            _sub(ac_el, "out", item["out_frame"])
            _add_file_ref(ac_el, asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)
            st = _sub(ac_el, "sourcetrack")
            _sub(st, "mediatype", "audio")
            _sub(st, "trackindex", 1)
            _add_audio_levels_filter(ac_el, item["level"], item["end_frame"] - item["start_frame"], item["fade_in_frames"], item["fade_out_frames"], item["in_frame"])

    # Ensure at least one audio track exists so Premiere always builds a valid sequence
    if audio_tracks_count == 0:
        empty_a = _sub(audio_el, "track")
        _sub(empty_a, "enabled", "TRUE")
        _sub(empty_a, "locked", "FALSE")

    # --- Register optional unused takes, bin media, and cast references ---
    unused_assets: list[tuple[str, _MediaAsset]] = []
    cast_assets: list[tuple[str, _MediaAsset]] = []
    if options.include_unused_takes:
        used_paths = {a.disk_path for a in shot_assets}
        for s_idx, shot in enumerate(doc["shots"], 1):
            chosen_id = shot.get("chosen_take")
            for take in shot.get("takes", []):
                t_path = resolve(take.get("path"))
                if t_path is None or not t_path.is_file():
                    continue
                if take.get("id") == chosen_id or t_path.resolve() in used_paths:
                    continue
                asset = registry.register(t_path, "unused", hint=take)
                unused_assets.append((f"Shot {s_idx:02d} ({take['id']})", asset))
        for item in doc.get("bin", []):
            b_path = resolve(item.get("path"))
            if b_path is None or not b_path.is_file():
                continue
            asset = registry.register(b_path, "bin")
            unused_assets.append((item.get("name") or asset.name, asset))
        for member in doc.get("cast", []):
            m_name = member.get("name") or member.get("id") or "Cast"
            for field_name in ("master", "voice"):
                m_path = resolve(member.get(field_name))
                if m_path is not None and m_path.is_file():
                    asset = registry.register(m_path, "cast")
                    cast_assets.append((f"{m_name} ({field_name})", asset))
            for idx_img, img_rel in enumerate(member.get("images") or [], 1):
                m_path = resolve(img_rel)
                if m_path is not None and m_path.is_file():
                    asset = registry.register(m_path, "cast")
                    cast_assets.append((f"{m_name} (ref {idx_img})", asset))

    # --- Project Bins ---
    def emit_bin(title: str, entries: list[tuple[str, _MediaAsset]]) -> None:
        if not entries:
            return
        b = _sub(proj_children, "bin")
        _sub(b, "name", title)
        bc = _sub(b, "children")
        seen_in_bin: set[str] = set()
        for label, asset in entries:
            if asset.file_id in seen_in_bin:
                continue
            seen_in_bin.add(asset.file_id)
            mc = _sub(bc, "clip", id=next_clip_id("binclip"))
            _sub(mc, "name", label)
            dur_f = max(1, int(round(asset.duration_s * (seq_fps if asset.kind != "video" else resolve_rate(asset.fps)[2]))))
            _sub(mc, "duration", dur_f)
            tb, ntsc, _ = resolve_rate(asset.fps if asset.kind == "video" else seq_fps)
            _add_rate(mc, tb, ntsc)
            media_node = _sub(mc, "media")
            if asset.kind in ("video", "image"):
                vt = _sub(_sub(media_node, "video"), "track")
                ci = _sub(vt, "clipitem", id=next_clip_id("binv"))
                _sub(ci, "name", label)
                _add_file_ref(ci, asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)
            if asset.has_audio:
                at = _sub(_sub(media_node, "audio"), "track")
                ci = _sub(at, "clipitem", id=next_clip_id("bina"))
                _sub(ci, "name", label)
                _add_file_ref(ci, asset, defined_files, registry, seq_tb, seq_ntsc, seq_fps)

    emit_bin("01_Shots", [(f"Shot {shots_by_id.get(c['shot'], (i + 1, {}))[0]:02d}_{shots_by_id.get(c['shot'], (i + 1, {}))[1].get('title') or c['shot']}", a) for i, (c, a) in enumerate(zip(clips, shot_assets))])
    emit_bin("02_Audio", [(a.name, a) for a in registry.assets if a.category == "audio"])
    emit_bin("03_Overlays", [(a.name, a) for a in registry.assets if a.category == "overlays"])
    emit_bin("04_Unused_Takes_and_Bin", unused_assets)
    emit_bin("05_Cast_References", cast_assets)

    srts: list[tuple[str, str]] = []
    if options.include_subtitles:
        srts = _build_subtitles(doc, clips, offsets, total_s, resolve, assemble_mod, sr_model)

    xml_text = _render_xml(xmeml)
    summary = {
        "clips": len(v1_entries),
        "duration_s": round(total_s, 2),
        "width": width,
        "height": height,
        "fps": round(seq_fps, 3),
        "video_tracks": 1 + overlay_tracks_count,
        "audio_tracks": audio_tracks_count,
        "transitions": transitions_count,
        "overlays": overlays_count,
        "subtitles": len(srts),
        "unused_takes": len(unused_assets),
        "markers": markers_count,
    }
    return xml_text, summary, registry, srts


def export_premiere_package(
    doc: dict[str, Any],
    resolve: Callable[[str | None], Path | None],
    out_dir: Path,
    options: PremiereExportOptions | None = None,
) -> tuple[Path, str, dict[str, Any]]:
    """Build a native .prproj, a portable project bundle, or legacy XMEML output.

    Returns (output_path, download_filename, summary).
    """
    options = options or PremiereExportOptions()
    out_dir.mkdir(parents=True, exist_ok=True)
    xml_text, summary, registry, srts = build_premiere_xml(doc, resolve, options)

    base = _safe_slug(doc.get("title") or "Showrunner", "Showrunner")
    stamp = int(time.time())
    xml_filename = f"{base}.xml"

    if options.mode in ("prproj", "prproj_bundle"):
        project_filename = f"{base}.prproj"

        def project_media_path(asset: _MediaAsset) -> str:
            if options.mode == "prproj_bundle":
                root = options.local_root.replace("\\", "/").strip().rstrip("/")
                return f"{root}/{asset.bundle_rel}" if root else asset.bundle_rel
            return _apply_path_override(asset.disk_path, options)

        project = build_prproj_from_xmeml(
            xml_text, registry.assets, doc.get("title") or base,
            summary["width"], summary["height"], summary["fps"], project_media_path,
        )
        if options.mode == "prproj":
            out_path = out_dir / f"{base}-{stamp}.prproj"
            out_path.write_bytes(project)
            return out_path, project_filename, summary

        bundle_name = f"{base}_premiere.zip"
        out_path = out_dir / f"{base}-{stamp}.zip"
        with zipfile.ZipFile(out_path, "w", allowZip64=True) as zf:
            zf.writestr(project_filename, project, compress_type=zipfile.ZIP_DEFLATED)
            for srt_name, srt_text in srts:
                zf.writestr(f"subtitles/{srt_name}", srt_text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
            for asset in registry.assets:
                if asset.disk_path.is_file():
                    zf.write(asset.disk_path, asset.bundle_rel, compress_type=zipfile.ZIP_STORED)
        return out_path, bundle_name, summary

    if options.mode == "xml":
        out_path = out_dir / f"{base}-{stamp}.xml"
        out_path.write_text(xml_text, encoding="utf-8")
        return out_path, xml_filename, summary

    zip_filename = f"{base}_premiere.zip"
    out_path = out_dir / f"{base}-{stamp}.zip"
    with zipfile.ZipFile(out_path, "w", allowZip64=True) as zf:
        zf.writestr(xml_filename, xml_text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for srt_name, srt_text in srts:
            zf.writestr(f"subtitles/{srt_name}", srt_text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for asset in registry.assets:
            if not asset.disk_path.is_file():
                continue
            compress = zipfile.ZIP_DEFLATED if asset.disk_path.suffix.lower() in (".json", ".srt", ".txt", ".svg") else zipfile.ZIP_STORED
            zf.write(asset.disk_path, asset.bundle_rel, compress_type=compress)
    return out_path, zip_filename, summary
