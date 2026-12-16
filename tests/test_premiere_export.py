"""Tests for Showrunner Premiere Pro exporter and ASGI integration."""
from __future__ import annotations

import asyncio
import gzip
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

# Find Showrunner from the normal WanGP plugin location or an explicit checkout path.
_WANGP_CANDIDATES = []
if os.environ.get("SHOWRUNNER_WANGP_ROOT"):
    _WANGP_CANDIDATES.append(Path(os.environ["SHOWRUNNER_WANGP_ROOT"]).expanduser())
_WANGP_CANDIDATES.append(PLUGIN_ROOT.parent.parent)
for candidate in _WANGP_CANDIDATES:
    if (candidate / "plugins" / "showrunner" / "assemble.py").is_file():
        if str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
        break


def _ensure_showrunner_deps_for_test():
    """Provide minimal stdlib shims ONLY if running outside WanGP's full Python env (e.g. system python)."""
    if "numpy" not in sys.modules:
        try:
            importlib.import_module("numpy")
        except ImportError:
            sys.modules["numpy"] = types.ModuleType("numpy")

    if "shared.utils.video_decode" not in sys.modules:
        try:
            importlib.import_module("shared.utils.video_decode")
        except ImportError:
            shared_pkg = sys.modules.setdefault("shared", types.ModuleType("shared"))
            utils_pkg = sys.modules.setdefault("shared.utils", types.ModuleType("shared.utils"))
            vd = types.ModuleType("shared.utils.video_decode")
            vd.frame_passthrough_args = lambda *a, **kw: []
            vd.resolve_media_binary = lambda name: shutil.which(name) or name
            utils_pkg.video_decode = vd
            shared_pkg.utils = utils_pkg
            sys.modules["shared.utils.video_decode"] = vd

    if "fastapi" not in sys.modules:
        try:
            importlib.import_module("fastapi")
        except ImportError:
            fa = types.ModuleType("fastapi")
            fa.FastAPI = object
            fa.HTTPException = Exception
            fa_resp = types.ModuleType("fastapi.responses")
            fa_resp.FileResponse = object
            pd = types.ModuleType("pydantic")

            class _BaseModel:
                def __init__(self, **kw):
                    for k, v in kw.items():
                        setattr(self, k, v)

            pd.BaseModel = _BaseModel
            pd.Field = lambda default=None, **kw: default
            st_bg = types.ModuleType("starlette.background")
            st_bg.BackgroundTask = object
            st_cc = types.ModuleType("starlette.concurrency")
            st_cc.run_in_threadpool = None
            sys.modules.setdefault("fastapi", fa)
            sys.modules.setdefault("fastapi.responses", fa_resp)
            sys.modules.setdefault("pydantic", pd)
            sys.modules.setdefault("starlette", types.ModuleType("starlette"))
            sys.modules.setdefault("starlette.background", st_bg)
            sys.modules.setdefault("starlette.concurrency", st_cc)


_ensure_showrunner_deps_for_test()

pkg_name = PLUGIN_ROOT.name
if pkg_name not in sys.modules:
    spec = importlib.util.spec_from_file_location(pkg_name, PLUGIN_ROOT / "__init__.py", submodule_search_locations=[str(PLUGIN_ROOT)])
    pkg_mod = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = pkg_mod
    spec.loader.exec_module(pkg_mod)

exporter = importlib.import_module(f"{pkg_name}.premiere_exporter")
bridge = importlib.import_module(f"{pkg_name}.showrunner_bridge")


def _make_sample_video(path: Path, duration_s: float = 2.0, fps: int = 24, width: int = 320, height: int = 180, with_audio: bool = True) -> None:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=navy:s={width}x{height}:r={fps}:d={duration_s}",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s}", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)


def _make_sample_wav(path: Path, duration_s: float = 6.0) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=48000:duration={duration_s}", str(path)],
        check=True,
    )


def _make_sample_png(path: Path, width: int = 320, height: int = 180) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=black@0.0:s={width}x{height}:d=1", "-frames:v", "1", str(path)],
        check=True,
    )


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required for media tests")
class TestPremiereExporter(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sr_premiere_test_"))
        self.media_dir = self.tmp / "media"
        self.media_dir.mkdir(parents=True)

        self.clip1 = self.media_dir / "shot1_t1.mp4"
        self.clip1_alt = self.media_dir / "shot1_t2.mp4"
        self.clip2 = self.media_dir / "shot2_t1.mp4"
        self.img3 = self.media_dir / "shot3_still.png"
        self.song = self.media_dir / "song.wav"
        self.narration = self.media_dir / "narration.wav"
        self.overlay1 = self.media_dir / "title.png"
        self.overlay2 = self.media_dir / "endcard.png"
        self.cast_img = self.media_dir / "hero.png"

        _make_sample_video(self.clip1, duration_s=2.0, fps=24, with_audio=True)
        _make_sample_video(self.clip1_alt, duration_s=2.0, fps=24, with_audio=True)
        _make_sample_video(self.clip2, duration_s=2.5, fps=24, with_audio=True)
        _make_sample_png(self.img3)
        _make_sample_wav(self.song, duration_s=10.0)
        _make_sample_wav(self.narration, duration_s=2.0)
        _make_sample_png(self.overlay1)
        _make_sample_png(self.overlay2)
        _make_sample_png(self.cast_img)

        self.doc = {
            "schema": 1,
            "id": "prod-1",
            "title": "Neon Night Test",
            "brief": {"kind": "short_film", "aspect": "16:9", "resolution": "720p", "song": "media/song.wav", "language": "en"},
            "cast": [{"id": "c1", "name": "Aria", "role": "lead", "master": "media/hero.png", "images": []}],
            "shots": [
                {
                    "id": "s1",
                    "title": "Opening Alley",
                    "section": "Intro",
                    "intent": "Rainy neon alley",
                    "included": True,
                    "duration_s": 2.0,
                    "chosen_take": "t1",
                    "sound": True,
                    "speed": 1.0,
                    "trim": [0.0, 2.0],
                    "transition": {"type": "cut", "duration_s": 0.0},
                    "dialogue": [{"speaker": "c1", "line": "Hello night.", "duration_s": 1.2}],
                    "takes": [
                        {"id": "t1", "kind": "video", "path": "media/shot1_t1.mp4", "width": 320, "height": 180, "fps": 24.0, "duration_s": 2.0, "has_audio": True},
                        {"id": "t2", "kind": "video", "path": "media/shot1_t2.mp4", "width": 320, "height": 180, "fps": 24.0, "duration_s": 2.0, "has_audio": True},
                    ],
                },
                {
                    "id": "s2",
                    "title": "Close Up",
                    "section": "Verse",
                    "intent": "Aria looks up",
                    "included": True,
                    "duration_s": 2.5,
                    "chosen_take": "t1",
                    "sound": True,
                    "speed": 0.5,
                    "trim": [0.0, 1.5],
                    "transition": {"type": "crossfade", "duration_s": 0.5},
                    "takes": [
                        {"id": "t1", "kind": "video", "path": "media/shot2_t1.mp4", "width": 320, "height": 180, "fps": 24.0, "duration_s": 2.5, "has_audio": True},
                    ],
                },
                {
                    "id": "s3",
                    "title": "Still Horizon",
                    "section": "Outro",
                    "intent": "Wide skyline",
                    "included": True,
                    "duration_s": 2.0,
                    "chosen_take": "t1",
                    "sound": False,
                    "transition": {"type": "fade_black", "duration_s": 0.5},
                    "takes": [
                        {"id": "t1", "kind": "image", "path": "media/shot3_still.png", "width": 320, "height": 180},
                    ],
                },
            ],
            "edit": {
                "audio_mode": "mix",
                "song_start_s": 1.0,
                "audio_tracks": [
                    {"path": "media/narration.wav", "start_s": 0.5, "in_s": 0.0, "out_s": 1.5, "gain_db": -3.0, "fade_in_s": 0.2, "fade_out_s": 0.2, "name": "VO Line"}
                ],
                "overlays": [
                    {"id": "o1", "path": "media/title.png", "style": "title", "text": "NEON NIGHT", "start_s": 0.2, "end_s": 2.0, "fade_s": 0.3},
                    {"id": "o2", "path": "media/endcard.png", "style": "end_card", "text": "FIN", "start_s": 4.5, "end_s": 6.4, "fade_s": 0.4},
                ],
                "subtitles": [],
            },
            "bin": [],
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _resolve(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        p = Path(rel)
        return p if p.is_absolute() else self.tmp / p

    def test_xml_structure_tracks_transitions_and_links(self):
        opts = exporter.PremiereExportOptions(mode="xml", path_replace_from=str(self.tmp), path_replace_to="Z:/Shows/Neon")
        xml_text, summary, registry, srts = exporter.build_premiere_xml(self.doc, self._resolve, opts)

        self.assertIn("<!DOCTYPE xmeml>", xml_text)
        root = ET.fromstring(xml_text)
        self.assertEqual(root.tag, "xmeml")
        self.assertEqual(root.attrib.get("version"), "4")

        seq = root.find("./project/children/sequence")
        self.assertIsNotNull if hasattr(self, "assertIsNotNull") else self.assertIsNotNone(seq)
        self.assertEqual(seq.findtext("name"), "Neon Night Test")
        self.assertEqual(seq.findtext("rate/timebase"), "24")
        self.assertEqual(seq.findtext("rate/ntsc"), "FALSE")

        v_tracks = seq.findall("./media/video/track")
        # V1 main + V2 overlays
        self.assertEqual(len(v_tracks), 2)
        v1_clips = v_tracks[0].findall("clipitem")
        v1_trans = v_tracks[0].findall("transitionitem")
        self.assertEqual(len(v1_clips), 3)
        self.assertEqual(len(v1_trans), 2)
        self.assertEqual(v1_trans[0].findtext("effect/effectid"), "Cross Dissolve")
        self.assertEqual(v1_trans[1].findtext("effect/effectid"), "Dip to Black")

        # Speed filter on shot 2 (0.5x -> 50)
        speed_val = v1_clips[1].findtext("./filter/effect[effectid='timeremap']/parameter[parameterid='speed']/value")
        self.assertEqual(speed_val, "50")

        # Image push-in scale filter on shot 3
        scale_kfs = v1_clips[2].findall("./filter/effect[effectid='basic']/parameter[parameterid='scale']/keyframe")
        self.assertEqual(len(scale_kfs), 2)

        # V2 overlays with opacity keyframes
        v2_clips = v_tracks[1].findall("clipitem")
        self.assertEqual(len(v2_clips), 2)
        op_kfs = v2_clips[0].findall("./filter/effect[effectid='opacity']/parameter[parameterid='opacity']/keyframe")
        self.assertGreaterEqual(len(op_kfs), 3)

        # Audio tracks: A1 (clip audio), A2 (song), A3 (narration)
        a_tracks = seq.findall("./media/audio/track")
        self.assertEqual(len(a_tracks), 3)
        # Ensure A1 never has overlapping clipitems
        a1_clips = a_tracks[0].findall("clipitem")
        for prev_c, next_c in zip(a1_clips, a1_clips[1:]):
            self.assertLessEqual(int(prev_c.findtext("end")), int(next_c.findtext("start")))

        # Path remap applied cleanly
        pathurls = [el.text for el in root.findall(".//file/pathurl") if el.text]
        self.assertTrue(all(u.startswith("file://localhost/Z:/Shows/Neon/") for u in pathurls), pathurls)

        # Canonical file deduplication: only one <file id=...> with <pathurl> per unique asset
        full_file_defs = root.findall(".//file[pathurl]")
        self.assertEqual(len(full_file_defs), len(registry.assets))

        # Bins emitted including unused take and cast reference
        bin_names = [b.findtext("name") for b in root.findall("./project/children/bin")]
        self.assertIn("01_Shots", bin_names)
        self.assertIn("04_Unused_Takes_and_Bin", bin_names)
        self.assertIn("05_Cast_References", bin_names)
        self.assertEqual(len(srts), 1)
        self.assertEqual(summary["clips"], 3)
        self.assertEqual(summary["transitions"], 2)
        self.assertEqual(summary["overlays"], 2)

    def test_bundle_zip_contains_xml_media_and_subtitles_without_readme(self):
        out_dir = self.tmp / "exports"
        opts = exporter.PremiereExportOptions(mode="bundle", local_root=r"D:\Premiere\NeonNight")
        out_path, filename, summary = exporter.export_premiere_package(self.doc, self._resolve, out_dir, opts)

        self.assertTrue(out_path.is_file())
        self.assertEqual(filename, "Neon_Night_Test_premiere.zip")
        with zipfile.ZipFile(out_path, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("Neon_Night_Test.xml", names)
            self.assertNotIn("README.txt", names)
            self.assertTrue(any(n.startswith("subtitles/") and n.endswith(".srt") for n in names))
            xml_text = zf.read("Neon_Night_Test.xml").decode("utf-8")
            root = ET.fromstring(xml_text)
            for url_el in root.findall(".//file/pathurl"):
                self.assertTrue(url_el.text.startswith("file://localhost/D:/Premiere/NeonNight/media/"))
                rel = url_el.text.split("/NeonNight/", 1)[1]
                self.assertIn(rel, names)
        self.assertEqual(summary["subtitles"], 1)

    def test_native_prproj_is_compressed_premiere_data_with_sequence_and_media(self):
        out_dir = self.tmp / "native"
        opts = exporter.PremiereExportOptions(mode="prproj")
        out_path, filename, summary = exporter.export_premiere_package(self.doc, self._resolve, out_dir, opts)

        self.assertTrue(out_path.is_file())
        self.assertTrue(filename.endswith(".prproj"))
        self.assertEqual(out_path.suffix, ".prproj")
        project_bytes = out_path.read_bytes()
        self.assertEqual(project_bytes[:2], b"\x1f\x8b")
        self.assertEqual(project_bytes[9], 10, "OS header byte matching the supplied Premiere sample")
        native_xml = gzip.decompress(project_bytes).decode("utf-8")
        self.assertTrue(native_xml.startswith('<?xml version="1.0" encoding="UTF-8" ?>\n'))
        self.assertTrue(native_xml.endswith("\n\n"))
        root = ET.fromstring(native_xml)
        self.assertEqual(root.tag, "PremiereData")
        self.assertEqual(root.attrib.get("Version"), "3")
        self.assertIsNotNone(root.find("./Project"))
        self.assertEqual(len(root.findall("./Sequence")), 1)
        self.assertGreaterEqual(len(root.findall("./VideoClipTrackItem")), 3)
        self.assertGreaterEqual(len(root.findall("./AudioClipTrackItem")), 3)
        object_ids = {node.get("ObjectID") for node in root.iter() if node.get("ObjectID")}
        object_uids = {node.get("ObjectUID") for node in root.iter() if node.get("ObjectUID")}
        self.assertTrue(all(ref.get("ObjectRef") in object_ids for ref in root.iter() if ref.get("ObjectRef")))
        self.assertTrue(all(ref.get("ObjectURef") in object_uids for ref in root.iter() if ref.get("ObjectURef")))
        self.assertEqual(summary["clips"], 3)

    def test_ntsc_fps_override(self):
        opts = exporter.PremiereExportOptions(mode="xml", fps=23.976)
        xml_text, summary, _, _ = exporter.build_premiere_xml(self.doc, self._resolve, opts)
        root = ET.fromstring(xml_text)
        self.assertEqual(root.findtext("./project/children/sequence/rate/timebase"), "24")
        self.assertEqual(root.findtext("./project/children/sequence/rate/ntsc"), "TRUE")
        self.assertAlmostEqual(summary["fps"], 23.976, places=2)

    def test_empty_takes_raises_clear_error(self):
        empty_doc = {"schema": 1, "id": "e", "title": "Empty", "brief": {"aspect": "16:9", "resolution": "720p"}, "shots": [{"id": "s1", "included": True, "takes": []}]}
        with self.assertRaises(ValueError):
            exporter.build_premiere_xml(empty_doc, self._resolve)

    def test_overlapping_overlays_pack_onto_multiple_tracks(self):
        doc = {
            **self.doc,
            "edit": {
                **self.doc["edit"],
                "overlays": [
                    {"id": "o1", "path": "media/title.png", "style": "title", "text": "Title A", "start_s": 0.2, "end_s": 2.5, "fade_s": 0.2},
                    {"id": "o2", "path": "media/endcard.png", "style": "lower_third", "text": "Title B", "start_s": 1.0, "end_s": 3.0, "fade_s": 0.2},
                ],
            },
        }
        xml_text, summary, _, _ = exporter.build_premiere_xml(doc, self._resolve)
        root = ET.fromstring(xml_text)
        v_tracks = root.findall("./project/children/sequence/media/video/track")
        # V1 + V2 + V3
        self.assertEqual(len(v_tracks), 3)
        self.assertEqual(summary["video_tracks"], 3)

    def test_remake_kept_source_and_audio_stretches(self):
        remake_src = self.media_dir / "source_remake.mp4"
        _make_sample_video(remake_src, duration_s=4.0, fps=24, with_audio=True)
        doc = {
            "schema": 1,
            "id": "remake-1",
            "title": "Remake Film",
            "brief": {"kind": "remake", "aspect": "16:9", "resolution": "720p", "source": "media/source_remake.mp4"},
            "remake": {"path": "media/source_remake.mp4", "fps": 24.0},
            "shots": [
                {
                    "id": "s1",
                    "title": "Kept Part",
                    "included": True,
                    "duration_s": 1.5,
                    "source_range": [0, 36],
                    "chosen_take": "t1",
                    "sound": True,
                    "takes": [{"id": "t1", "kind": "video", "path": "media/shot1_t1.mp4", "kept_source": True, "width": 320, "height": 180, "fps": 24.0, "duration_s": 1.5, "has_audio": True}],
                },
                {
                    "id": "s2",
                    "title": "AI Part",
                    "included": True,
                    "duration_s": 1.5,
                    "source_range": [36, 72],
                    "chosen_take": "t1",
                    "sound": True,
                    "takes": [{"id": "t1", "kind": "video", "path": "media/shot2_t1.mp4", "width": 320, "height": 180, "fps": 24.0, "duration_s": 2.5, "has_audio": True}],
                },
            ],
            "edit": {"audio_mode": "clips"},
        }
        xml_text, summary, _, _ = exporter.build_premiere_xml(doc, self._resolve)
        root = ET.fromstring(xml_text)
        self.assertEqual(summary["clips"], 2)
        v1_clips = root.findall("./project/children/sequence/media/video/track[1]/clipitem")
        self.assertEqual(len(v1_clips), 2)
        # First clip points to remake source
        self.assertIn("source_remake.mp4", v1_clips[0].findtext("file/name") or "")
        # Contiguous source audio stretch on A1
        a1_clips = root.findall("./project/children/sequence/media/audio/track[1]/clipitem")
        self.assertEqual(len(a1_clips), 1)
        self.assertEqual(int(a1_clips[0].findtext("end")), 72)


class TestHtmlInjectMiddleware(unittest.TestCase):
    def test_injects_script_on_root_html_and_passes_through_others(self):
        async def fake_app(scope, receive, send):
            if scope["path"] == "/":
                body = b"<!doctype html><html><body><div id='app'></div></body></html>"
                await send({
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(body)).encode())],
                })
                await send({"type": "http.response.body", "body": body, "more_body": False})
            else:
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"ok":true}', "more_body": False})

        mw = bridge._ShowrunnerHtmlInjectMiddleware(fake_app)

        async def run_req(path: str):
            sent = []
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}
            async def send(msg):
                sent.append(msg)
            await mw({"type": "http", "method": "GET", "path": path, "headers": [(b"accept-encoding", b"gzip")]}, receive, send)
            return sent

        msgs = asyncio.run(run_req("/"))
        html_out = msgs[1]["body"].decode("utf-8")
        self.assertIn('<script type="module" src="premiere/premiere.js"></script>', html_out)
        hdrs = dict(msgs[0]["headers"])
        self.assertEqual(int(hdrs[b"content-length"]), len(msgs[1]["body"]))

        api_msgs = asyncio.run(run_req("/api/state"))
        self.assertEqual(api_msgs[1]["body"], b'{"ok":true}')

    def test_injects_mount_qualified_script_for_mounted_showrunner_path(self):
        async def fake_app(scope, receive, send):
            body = b"<!doctype html><html><body><div id='app'></div></body></html>"
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html; charset=utf-8")]})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        mw = bridge._ShowrunnerHtmlInjectMiddleware(fake_app)
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(mw(
            {"type": "http", "method": "GET", "path": "/showrunner/", "root_path": "/showrunner"},
            receive,
            send,
        ))
        html_out = sent[1]["body"].decode("utf-8")
        self.assertIn('<script type="module" src="/showrunner/premiere/premiere.js"></script>', html_out)


class TestPluginHook(unittest.TestCase):
    def test_plugin_wraps_showrunner_web_app_idempotently(self):
        from dataclasses import dataclass

        class DummyWAN2GPPlugin:
            def __init__(self):
                self.tabs = {}
                self.name = ""
                self.version = "1.0.0"
                self.description = ""

        @dataclass
        class DummyWebApp:
            path: str
            factory: object
            plugin_id: str = "showrunner"
            name: str = "Showrunner"

        fake_plugins_mod = types.ModuleType("shared.utils.plugins")
        fake_plugins_mod.WAN2GPPlugin = DummyWAN2GPPlugin
        fake_plugins_mod._ACTIVE_WEB_APPS = {}

        shared_pkg = sys.modules.setdefault("shared", types.ModuleType("shared"))
        utils_pkg = sys.modules.setdefault("shared.utils", types.ModuleType("shared.utils"))
        utils_pkg.plugins = fake_plugins_mod
        shared_pkg.utils = utils_pkg
        sys.modules["shared.utils.plugins"] = fake_plugins_mod

        plugin_mod = importlib.import_module(f"{pkg_name}.plugin")

        called = {"factory": 0, "installed": 0}

        class FakeOwner:
            showrunner = object()

            def create_web_app(self):
                called["factory"] += 1
                return types.SimpleNamespace(state=types.SimpleNamespace())

        owner = FakeOwner()
        fake_plugins_mod._ACTIVE_WEB_APPS["/showrunner"] = DummyWebApp("/showrunner", owner.create_web_app)

        orig_install = plugin_mod.install_premiere_extension
        plugin_mod.install_premiere_extension = lambda app, sr: called.__setitem__("installed", called["installed"] + 1) or app
        try:
            inst = plugin_mod.ShowrunnerPremierePlugin()
            inst.setup_ui()
            inst.post_ui_setup({})
            app = fake_plugins_mod._ACTIVE_WEB_APPS["/showrunner"].factory()
            self.assertIsNotNone(app)
            self.assertEqual(called["factory"], 1)
            self.assertEqual(called["installed"], 1)
        finally:
            plugin_mod.install_premiere_extension = orig_install


if __name__ == "__main__":
    unittest.main()
