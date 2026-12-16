"""Native Adobe Premiere Pro (.prproj) project generator.

Generates gzip-compressed <PremiereData Version="3"> XML (Project Version="38")
using verified ClassIDs, ticks (254,016,000,000 ticks/sec), media/stream
descriptors, project bins, multi-track video/audio timelines, speed retiming,
and sequence settings so the exported .prproj opens directly in Premiere Pro
via File -> Open Project... or double-click.
"""
from __future__ import annotations

import json
import struct
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
import zlib
from pathlib import Path
from typing import Any

TICKS_PER_SECOND = 254_016_000_000
AUDIO_SAMPLE_RATE = 48_000
AUDIO_TICKS_PER_SAMPLE = TICKS_PER_SECOND // AUDIO_SAMPLE_RATE  # 5,292,000
NO_BOUNDARY_TICKS = -101_606_400_000_000_000
STILL_DURATION_TICKS = 10_973_491_200_000_000  # ~12 hours, standard Premiere still duration

VIDEO_MEDIA_TYPE = "228cda18-3625-4d2d-951e-348879e4ed93"
AUDIO_MEDIA_TYPE = "80b8e3d5-6dca-4195-aefb-cb5f407ab009"

# Verified ClassIDs from real Adobe Premiere Pro projects (Project Version 38)
CLASS_IDS = {
    "Project": ("62ad66dd-0dcd-42da-a660-6d8fbde94876", "38"),
    "ProjectSettings": ("50c16708-a1a1-4d2f-98d5-4e283ae28353", "18"),
    "VideoSettings": ("58474264-30c4-43a2-bba5-dc0812df8a3a", "9"),
    "AudioSettings": ("6baf5521-b132-4634-840e-13cec5bc86a4", "7"),
    "CompileSettings": ("18a35d66-597e-4157-b783-938b5bec3547", "4"),
    "VideoCompileSettings": ("db372db5-7de2-4d3c-98ae-f42659d77b22", "9"),
    "AudioCompileSettings": ("34b10007-ab6d-49a7-bac5-7b60d919e387", "6"),
    "CaptureSettings": ("328c2aa2-47f9-4211-805b-b6a6dbd4ca29", "10"),
    "DefaultSequenceSettings": ("567bdf53-d6d9-4d61-b2f1-f4834bebea9b", "2"),
    "ScratchDiskSettings": ("4c6ed82b-a81c-4df1-8bd0-750504c4b560", "4"),
    "IngestSettings": ("2db8f76b-2c37-48ee-925d-9a4f7278152d", "1"),
    "WorkspaceSettings": ("c4372273-e1aa-4683-98aa-a2ceadf3066c", "1"),
    "RootProjectItem": ("1c307a89-9318-47d7-a583-bf2553736543", "1"),
    "BinProjectItem": ("dbfd6653-24da-480e-a35e-ba45e9504e4b", "1"),
    "ClipProjectItem": ("cb4e0ed7-aca1-4171-8525-e3658dec06dd", "1"),
    "MasterClip": ("fb11c33a-b0a9-4465-aa94-b6d5db2628cf", "11"),
    "ClipLoggingInfo": ("77ab7fdd-dcdf-465d-9906-7a330ca1e738", "8"),
    "ClipChannelGroupVectorSerializer": ("a3127a8c-95d4-456e-a7f5-171b3f922426", "1"),
    "ClipChannelVectorSerializer": ("333d203b-3a53-4195-8894-fc7523ff3dc7", "1"),
    "ClipChannelSerializer": ("5c89aa7a-89a6-4483-becd-f2b1def42316", "1"),
    "Media": ("7a5c103e-f3ac-4391-b6b4-7cc3d2f9a7ff", "27"),
    "VideoStream": ("a36e4719-3ec6-4a0c-ab11-8b4aab377aa5", "19"),
    "AudioStream": ("0b5cf52f-2b85-4863-890b-8844b64ecfe9", "7"),
    "VideoMediaSource": ("e64ddf74-8fac-4682-8aa8-0e0ca2248949", "2"),
    "AudioMediaSource": ("f588da05-fc2a-4fbc-9383-74d653b379e3", "2"),
    "VideoSequenceSource": ("4752dfa9-7a7e-4a3b-a25b-cafde1a8d036", "3"),
    "AudioSequenceSource": ("e8d4cc83-38cb-491f-9d94-e5f7e3b205ee", "7"),
    "Sequence": ("6a15d903-8739-11d5-af2d-9b7855ad8974", "11"),
    "VideoTrackGroup": ("9e9abf7a-0918-49c2-91ae-991b5dde77bb", "12"),
    "AudioTrackGroup": ("9b9238b9-53a8-4cc3-b03f-b36246d052e6", "6"),
    "VideoClipTrack": ("f68dcd81-8805-11d5-af2d-9bfa89d4ddd4", "1"),
    "AudioClipTrack": ("097f6203-99ae-11d5-84f2-8cf14bde7040", "6"),
    "AudioMixTrack": ("4b1d8400-e89e-11d5-abc4-a1a13b1e80a0", "4"),
    "AudioTrackInlet": ("be3af080-e8c6-11d5-abc4-a1c6d5dee670", "3"),
    "VideoClipTrackItem": ("368b0406-29e3-4923-9fcd-094fbf9a1089", "6"),
    "AudioClipTrackItem": ("064ec682-9ba6-11d5-af2d-9ca32c7d6164", "6"),
    "SubClip": ("e0c58dc9-dbdd-4166-aef7-5db7e3f22e84", "5"),
    "VideoClip": ("9308dbef-2440-4acb-9ab2-953b9a4e82ec", "11"),
    "AudioClip": ("b8830d03-de02-41ee-84ec-fe566dc70cd9", "8"),
    "VideoComponentChain": ("0970e08a-f58f-4108-b29a-1a717b8e12e2", "3"),
    "AudioComponentChain": ("3cb131d1-d3c0-47ae-a19a-bdf75ea11674", "3"),
    "AudioFader": ("1a38c583-ed5c-11d5-abc4-c1cbf61ec590", "3"),
    "AudioMeter": ("72ea4700-f615-11d5-abc4-c186585e63e0", "2"),
    "StereoToStereoPanProcessor": ("7bf86a01-efbe-11d5-abc4-c1ce2b1e9090", "1"),
    "DefaultPanProcessor": ("33a94282-ee2c-11d5-abc4-c1cd7f9e3c10", "2"),
    "AudioComponentParamFloat": ("a714635e-a628-4b27-9d59-77eba47dbc1a", "9"),
    "AudioComponentParamBool": ("32657501-3aa4-445f-a49b-d09ecb9fa1ae", "9"),
    "SecondaryContent": ("f9d004b5-cb04-4e2f-af6f-64fadc2c4be9", "1"),
    "Markers": ("bee50706-b524-416c-9f03-b596ce5f6866", "4"),
}


def _uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"showrunner-prproj:{seed}"))


def _ticks_per_frame(fps: float) -> int:
    return max(1, int(round(TICKS_PER_SECOND / max(1.0, float(fps)))))


def _frames_to_ticks(frames: int, tpf: int) -> int:
    return max(0, int(frames) * int(tpf))


def _sec_to_ticks(seconds: float) -> int:
    return max(0, int(round(float(seconds) * TICKS_PER_SECOND)))


def _format_native_path(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) >= 2 and text[1] == ":":
        return text.replace("/", "\\")
    return text.replace("\\", "/")


def _el(parent: ET.Element, tag: str, text: Any = None, **attrib: str) -> ET.Element:
    node = ET.SubElement(parent, tag, attrib)
    if text is not None:
        node.text = str(text)
    return node


def _obj(root: ET.Element, tag: str, oid: str | None = None, uid: str | None = None, class_key: str | None = None) -> ET.Element:
    class_id, version = CLASS_IDS[class_key or tag]
    attrib: dict[str, str] = {}
    if oid is not None:
        attrib["ObjectID"] = str(oid)
    if uid is not None:
        attrib["ObjectUID"] = str(uid)
    attrib["ClassID"] = class_id
    attrib["Version"] = version
    return ET.SubElement(root, tag, attrib)


def _channel_layout(channels: int) -> str:
    if channels <= 1:
        return json.dumps([{"channellabel": 100}], separators=(",", ":"))
    return json.dumps([{"channellabel": 100}, {"channellabel": 101}], separators=(",", ":"))


def _serialize_project_xml(root: ET.Element) -> str:
    """Serialize the XML with Premiere's observed declaration and XML spelling."""
    ET.indent(root, space="\t")
    parts: list[str] = ['<?xml version="1.0" encoding="UTF-8" ?>\n']

    def write(node: ET.Element) -> None:
        parts.append("<" + node.tag)
        for key, value in node.attrib.items():
            escaped = escape(str(value), {'"': "&quot;", "\r": "&#13;", "\n": "&#10;", "\t": "&#9;"})
            parts.append(f' {key}="{escaped}"')
        if not len(node) and not node.text:
            parts.append("/>")
            return
        parts.append(">")
        if node.text:
            if len(node) and node.text.isspace():
                parts.append(node.text)
            else:
                parts.append(escape(node.text, {"\r": "&#13;", "\n": "&#10;"}))
        for child in node:
            write(child)
            if child.tail:
                if not child.tail.isspace():
                    raise ValueError(f"Unexpected mixed XML content after <{child.tag}>.")
                parts.append(child.tail)
        parts.append("</" + node.tag + ">")

    write(root)
    return "".join(parts) + "\n\n"


class _PrprojBuilder:
    """Constructs a complete PremiereData v3 XML document."""

    def __init__(self, title: str, width: int, height: int, fps: float):
        self.title = title or "Showrunner Sequence"
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self.tpf = _ticks_per_frame(self.fps)
        self.audio_tpf = AUDIO_TICKS_PER_SAMPLE

        self._next_oid = 1
        self._next_node_id = 1000001
        self.root = ET.Element("PremiereData", Version="3")
        _el(self.root, "Project", ObjectRef="1")
        self.objects: list[ET.Element] = []

        self.project_uid = _uid(f"project:{self.title}")
        self.root_item_uid = _uid(f"root:{self.title}")
        self.seq_uid = _uid(f"sequence:{self.title}")

    def alloc_id(self) -> str:
        val = str(self._next_oid)
        self._next_oid += 1
        return val

    def alloc_node_id(self) -> str:
        val = str(self._next_node_id)
        self._next_node_id += 1
        return val

    def add_obj(self, tag: str, *, use_uid: bool = False, uid_seed: str = "", class_key: str | None = None) -> tuple[str, ET.Element]:
        class_id, version = CLASS_IDS[class_key or tag]
        attrib: dict[str, str] = {}
        if use_uid:
            ident = _uid(uid_seed or f"{tag}:{self._next_oid}")
            attrib["ObjectUID"] = ident
        else:
            ident = self.alloc_id()
            attrib["ObjectID"] = ident
        attrib["ClassID"] = class_id
        attrib["Version"] = version
        elem = ET.Element(tag, attrib)
        self.objects.append(elem)
        return ident, elem

    def _emit_video_settings(self, width: int, height: int, tpf: int) -> str:
        vid_id, vs = self.add_obj("VideoSettings")
        _el(vs, "FrameRate", tpf)
        _el(vs, "FrameSize", f"0,0,{width},{height}")
        _el(vs, "PixelAspectRatio", "1,1")
        _el(vs, "MaximumBitDepth", "false")
        return vid_id

    def _emit_audio_settings(self) -> str:
        aud_id, aus = self.add_obj("AudioSettings")
        _el(aus, "FrameRate", self.audio_tpf)
        _el(aus, "ChannelType", "1")
        return aud_id

    def _emit_compile_settings_pair(self, compiler_fourcc: str = "0", file_fourcc: str = "0") -> str:
        vs_id = self._emit_video_settings(self.width, self.height, self.tpf)
        as_id = self._emit_audio_settings()

        vcs_id, vcs = self.add_obj("VideoCompileSettings")
        _el(vcs, "VideoSettings", ObjectRef=vs_id)
        _el(vcs, "VideoCompilerClassIDFourCC", compiler_fourcc)
        _el(vcs, "VideoFileTypeFourCC", file_fourcc)
        _el(vcs, "Compressor", "1685480224")
        _el(vcs, "Depth", "24")
        _el(vcs, "Aspect43", "false")
        _el(vcs, "Quality", "100")
        _el(vcs, "UseDataRate", "false")
        _el(vcs, "DataRate", "3500")
        _el(vcs, "ForceRecompress", "true")
        _el(vcs, "ForceRecompressValue", "2")
        _el(vcs, "Deinterlace", "false")
        _el(vcs, "IgnoreVideoFilters", "false")
        _el(vcs, "OptimizeStills", "false")
        _el(vcs, "FramesAtMarkers", "false")
        _el(vcs, "RealTimePreview", "true")
        _el(vcs, "VideoFieldType", "0")
        _el(vcs, "DoKeyframeEveryNFrames", "false")
        _el(vcs, "DoKeyframeEveryNFramesValue", "0")
        _el(vcs, "AddKeyframesAtMarkers", "false")
        _el(vcs, "AddKeyframesAtEdits", "false")
        _el(vcs, "RelativeFrameSize", "1")
        _el(vcs, "RenderDepth", "0")

        acs_id, acs = self.add_obj("AudioCompileSettings")
        _el(acs, "AudioSettings", ObjectRef=as_id)
        _el(acs, "Compressor", "1380013856")
        _el(acs, "Interleave", "1")
        _el(acs, "SampleType", "3")

        cs_id, cs = self.add_obj("CompileSettings")
        _el(cs, "VideoCompileSettings", ObjectRef=vcs_id)
        _el(cs, "AudioCompileSettings", ObjectRef=acs_id)
        _el(cs, "CompilerClassIDFourCC", compiler_fourcc)
        _el(cs, "CompilerFourCC", file_fourcc)
        _el(cs, "ExportVideo", "true")
        _el(cs, "ExportAudio", "true")
        _el(cs, "AddToProjectWhenFinished", "true")
        _el(cs, "BeepWhenFinished", "false")
        _el(cs, "ExportWorkAreaOnly", "false")
        _el(cs, "EmbedProjectLink", "false")
        return cs_id

    def emit_project_boilerplate(self) -> ET.Element:
        proj_id, proj = self.add_obj("Project")
        assert proj_id == "1"

        node = _el(proj, "Node", Version="1")
        props = _el(node, "Properties", Version="1")
        _el(props, "TL.PJSnappingState", "1")
        _el(props, "MZ.Project.ApplicationID", "Pro")
        _el(props, "MZ.Project.GUID", self.project_uid)
        _el(props, "MZ.Project.WorkspaceName", "Editing")
        _el(props, "MZ.Prefs.UseProjectItemOrMasterClipProperiesForTrackItems", "false")
        _el(props, "MZ.PrefixKey.OpenSequenceGuidList.1", self.seq_uid)
        _el(props, "ProjectViewState.Version", "2")

        # ProjectSettings and compile settings
        ps_vs_id = self._emit_video_settings(self.width, self.height, self.tpf)
        ps_as_id = self._emit_audio_settings()
        ps_vcs_vs = self._emit_video_settings(self.width, self.height, self.tpf)
        ps_acs_as = self._emit_audio_settings()

        ps_vcs_id, ps_vcs = self.add_obj("VideoCompileSettings")
        _el(ps_vcs, "VideoSettings", ObjectRef=ps_vcs_vs)
        _el(ps_vcs, "VideoCompilerClassIDFourCC", "1061109567")
        _el(ps_vcs, "VideoFileTypeFourCC", "1299148630")
        _el(ps_vcs, "Compressor", "1685480224")
        _el(ps_vcs, "Depth", "24")
        _el(ps_vcs, "Aspect43", "false")
        _el(ps_vcs, "Quality", "100")
        _el(ps_vcs, "UseDataRate", "false")
        _el(ps_vcs, "DataRate", "3500")
        _el(ps_vcs, "ForceRecompress", "true")
        _el(ps_vcs, "ForceRecompressValue", "2")
        _el(ps_vcs, "Deinterlace", "false")
        _el(ps_vcs, "IgnoreVideoFilters", "false")
        _el(ps_vcs, "OptimizeStills", "false")
        _el(ps_vcs, "FramesAtMarkers", "false")
        _el(ps_vcs, "RealTimePreview", "true")
        _el(ps_vcs, "VideoFieldType", "0")
        _el(ps_vcs, "DoKeyframeEveryNFrames", "false")
        _el(ps_vcs, "DoKeyframeEveryNFramesValue", "0")
        _el(ps_vcs, "AddKeyframesAtMarkers", "false")
        _el(ps_vcs, "AddKeyframesAtEdits", "false")
        _el(ps_vcs, "RelativeFrameSize", "1")
        _el(ps_vcs, "RenderDepth", "0")

        ps_acs_id, ps_acs = self.add_obj("AudioCompileSettings")
        _el(ps_acs, "AudioSettings", ObjectRef=ps_acs_as)
        _el(ps_acs, "Compressor", "1380013856")
        _el(ps_acs, "Interleave", "1")
        _el(ps_acs, "SampleType", "3")

        cap_id, cap = self.add_obj("CaptureSettings")
        _el(cap, "RecordModuleDisplayName", "DV")
        _el(cap, "RecorderID", "7d3215db-d698-4977-9602-7dc209b0d6b1")
        _el(cap, "VideoFrameRate", self.tpf)
        _el(cap, "VideoFrameSize", f"0,0,{self.width},{self.height}")
        _el(cap, "VideoCompressorFourCC", "0")
        _el(cap, "AudioCompressorFourCC", "0")
        _el(cap, "AudioFrameRate", "9223372036854775807")
        _el(cap, "AudioSampleType", "-1")
        _el(cap, "AudioChannelType", "0")
        _el(cap, "AbortCaptureOnDroppedFrames", "false")

        dss_id, dss = self.add_obj("DefaultSequenceSettings")
        _el(dss, "TotalVideoTracks", "1")
        _el(dss, "DefaultAudioStandardMonoTracks", "0")
        _el(dss, "DefaultAudioStandardStereoTracks", "1")
        _el(dss, "DefaultAudioStandard51Tracks", "0")
        _el(dss, "DefaultAudioSubmixMonoTracks", "0")
        _el(dss, "DefaultAudioSubmixStereoTracks", "0")
        _el(dss, "DefaultAudioSubmix51Tracks", "0")

        ps_id, ps = self.add_obj("ProjectSettings")
        _el(ps, "VideoSettings", ObjectRef=ps_vs_id)
        _el(ps, "AudioSettings", ObjectRef=ps_as_id)
        _el(ps, "VideoCompileSettings", ObjectRef=ps_vcs_id)
        _el(ps, "AudioCompileSettings", ObjectRef=ps_acs_id)
        _el(ps, "CaptureSettings", ObjectRef=cap_id)
        _el(ps, "DefaultSequenceSettings", ObjectRef=dss_id)
        _el(ps, "EditingModeID", "00000000-0000-0000-0000-000000000000")
        _el(ps, "PreviewFileFormatID", "00000000-0000-0000-0000-000000000000")
        _el(ps, "VideoTimeDisplay", "102")
        _el(ps, "VideoTimeDisplayInitial", "102")
        _el(ps, "AudioTimeDisplay", "200")
        _el(ps, "ActionSafeWidth", "10")
        _el(ps, "ActionSafeHeight", "10")
        _el(ps, "TitleSafeWidth", "20")
        _el(ps, "TitleSafeHeight", "20")
        _el(ps, "ShouldScaleMedia", "false")
        _el(ps, "UsePreviewCache", "false")
        _el(ps, "GraphicsWhiteLuminance", "100")

        movie_cs = self._emit_compile_settings_pair()
        still_cs = self._emit_compile_settings_pair()
        audio_cs = self._emit_compile_settings_pair()
        custom_cs = self._emit_compile_settings_pair()
        preview_cs = self._emit_compile_settings_pair("1061109567", "1299148630")

        sd_id, sd = self.add_obj("ScratchDiskSettings")
        for tag in (
            "CapturedVideoLocation0", "CapturedAudioLocation0",
            "VideoPreviewLocation0", "AudioPreviewLocation0",
            "AutoSaveLocation0", "CCLibrariesLocation0",
            "CapsuleMediaLocation0", "DVDEncodingLocation0",
            "TransferMediaLocation0",
        ):
            _el(sd, tag, "SameAsProject")

        ing_id, ing = self.add_obj("IngestSettings")
        _el(ing, "Enabled", "false")
        _el(ing, "Action", "copy")
        _el(ing, "CopyDestination", "SameAsProject")
        _el(ing, "ProxyDestination", "SameAsProject")

        ws_id, _ = self.add_obj("WorkspaceSettings")

        _el(proj, "RootProjectItem", ObjectURef=self.root_item_uid)
        _el(proj, "ProjectSettings", ObjectRef=ps_id)
        _el(proj, "MovieCompileSettings", ObjectRef=movie_cs)
        _el(proj, "StillCompileSettings", ObjectRef=still_cs)
        _el(proj, "AudioCompileSettings", ObjectRef=audio_cs)
        _el(proj, "CustomCompileSettings", ObjectRef=custom_cs)
        _el(proj, "VideoPreviewCompileSettings", ObjectRef=preview_cs)
        _el(proj, "ScratchDiskSettings", ObjectRef=sd_id)
        _el(proj, "IngestSettings", ObjectRef=ing_id)
        _el(proj, "ProjectWorkspace", ObjectRef=ws_id)
        _el(proj, "NextSequenceID", "2")
        return proj

    def emit_audio_component_chain(self, channels: int = 2) -> str:
        acc_id, acc = self.add_obj("AudioComponentChain")
        cc = _el(acc, "ComponentChain", Version="3")
        node = _el(cc, "Node", Version="1")
        props = _el(node, "Properties", Version="1")
        _el(props, "MZ.ComponentChain.ActiveComponentID", "1")
        _el(props, "MZ.ComponentChain.ActiveComponentParamIndex", "4294967295")
        _el(acc, "DefaultVol", "true")
        _el(acc, "DefaultVolumeComponentID", "1")
        _el(acc, "DefaultChannelVolumeComponentID", "2")
        _el(acc, "ChannelType", "0" if channels == 1 else "1")
        _el(acc, "FrameRate", self.audio_tpf)
        _el(acc, "AutomationMode", "1")
        _el(acc, "AudioChannelLayout", _channel_layout(channels))
        return acc_id

    def emit_video_component_chain(self) -> str:
        vcc_id, vcc = self.add_obj("VideoComponentChain")
        cc = _el(vcc, "ComponentChain", Version="3")
        node = _el(cc, "Node", Version="1")
        props = _el(node, "Properties", Version="1")
        _el(props, "MZ.ComponentChain.ActiveComponentID", "2")
        _el(props, "MZ.ComponentChain.ActiveComponentParamIndex", "4294967295")
        _el(vcc, "DefaultMotion", "true")
        _el(vcc, "DefaultMotionComponentID", "1")
        _el(vcc, "DefaultOpacity", "true")
        _el(vcc, "DefaultOpacityComponentID", "2")
        return vcc_id

    def emit_audio_track_chain_and_panner(self) -> tuple[str, str]:
        vol_id, vol = self.add_obj("AudioComponentParam", class_key="AudioComponentParamFloat")
        _el(vol, "Node", Version="1")
        _el(vol, "IsInverted", "false")
        _el(vol, "RangeLocked", "false")
        _el(vol, "UnitsString", "dB")
        _el(vol, "UpperBound", "5.6234130859375")
        _el(vol, "StartKeyframe", "-91445760000000000,1.,0,0,0.,0.,0.,0.")
        _el(vol, "ParameterControlType", "2")
        _el(vol, "Name", "Volume")

        mute_id, mute = self.add_obj("AudioComponentParam", class_key="AudioComponentParamBool")
        _el(mute, "Node", Version="1")
        _el(mute, "IsInverted", "false")
        _el(mute, "RangeLocked", "false")
        _el(mute, "StartKeyframe", "-91445760000000000,false,0,0,0.,0.,0.,0.")
        _el(mute, "ParameterControlType", "4")
        _el(mute, "Name", "Mute")

        fader_id, fader = self.add_obj("AudioFader")
        ac = _el(fader, "AudioComponent", Version="2")
        comp = _el(ac, "Component", Version="3")
        _el(comp, "Node", Version="1")
        _el(comp, "Intrinsic", "false")
        params = _el(comp, "Params", Version="1")
        _el(params, "Param", Index="0", ObjectRef=vol_id)
        _el(params, "Param", Index="1", ObjectRef=mute_id)
        _el(comp, "Bypass", "false")
        _el(comp, "ID", "1")
        _el(ac, "AudioComponentType", "1")
        _el(ac, "FrameRate", self.audio_tpf)
        _el(ac, "ChannelType", "1")

        meter_id, meter = self.add_obj("AudioMeter")
        _el(meter, "NumChannels", "2")
        mac = _el(meter, "AudioComponent", Version="2")
        mcomp = _el(mac, "Component", Version="3")
        _el(mcomp, "Node", Version="1")
        _el(mcomp, "Intrinsic", "false")
        _el(mcomp, "Bypass", "false")
        _el(mcomp, "ID", "2")
        _el(mac, "AudioComponentType", "2")
        _el(mac, "FrameRate", self.audio_tpf)
        _el(mac, "ChannelType", "1")

        chain_id, chain = self.add_obj("AudioComponentChain")
        cc = _el(chain, "ComponentChain", Version="3")
        _el(cc, "Node", Version="1")
        _el(cc, "NextComponentID", "3")
        comps = _el(cc, "Components", Version="1")
        _el(comps, "Component", Index="0", ObjectRef=fader_id)
        _el(comps, "Component", Index="1", ObjectRef=meter_id)
        _el(chain, "AutomationMode", "1")
        _el(chain, "FrameRate", self.audio_tpf)
        _el(chain, "ChannelType", "1")

        bal_id, bal = self.add_obj("AudioComponentParam", class_key="AudioComponentParamFloat")
        _el(bal, "Node", Version="1")
        _el(bal, "IsInverted", "true")
        _el(bal, "CurrentValue", "0.5")
        _el(bal, "RangeLocked", "true")
        _el(bal, "StartKeyframe", "-91445760000000000,0.5,0,0,0.,0.,0.,0.")
        _el(bal, "ParameterControlType", "2")
        _el(bal, "Name", "Balance")

        pan_id, pan = self.add_obj("StereoToStereoPanProcessor")
        pp = _el(pan, "PanProcessor", Version="2")
        pac = _el(pp, "AudioComponent", Version="2")
        pcomp = _el(pac, "Component", Version="3")
        _el(pcomp, "Node", Version="1")
        _el(pcomp, "Intrinsic", "false")
        pparams = _el(pcomp, "Params", Version="1")
        _el(pparams, "Param", Index="0", ObjectRef=bal_id)
        _el(pcomp, "Bypass", "false")
        _el(pcomp, "ID", "4294967280")
        _el(pac, "AudioComponentType", "0")
        _el(pac, "FrameRate", self.audio_tpf)
        _el(pac, "ChannelType", "1")

        return chain_id, pan_id

    def emit_channel_group_serializer(self, channels: int = 2) -> str:
        ch_refs = []
        for idx in range(max(1, min(2, channels))):
            ch_id, ch = self.add_obj("ClipChannelSerializer")
            _el(ch, "SourceClipIndex", "0")
            _el(ch, "mSourceChannelIndex", idx)
            ch_refs.append(ch_id)
        vec_id, vec = self.add_obj("ClipChannelVectorSerializer")
        chs = _el(vec, "ClipChannels", Version="1")
        for idx, ch_id in enumerate(ch_refs):
            _el(chs, "ClipChannelItem", Index=str(idx), ObjectRef=ch_id)
        _el(vec, "ChannelType", "0" if channels == 1 else "1")

        grp_id, grp = self.add_obj("ClipChannelGroupVectorSerializer")
        vecs = _el(grp, "ClipChannelVectors", Version="1")
        _el(vecs, "ClipChannelVectorItem", Index="0", ObjectRef=vec_id)
        return grp_id

    def emit_media_asset(self, asset: Any, abs_path: str, rel_path: str | None) -> dict[str, Any]:
        """Emit Media, VideoStream/AudioStream, MediaSource(s), MasterClip, and ClipProjectItem."""
        media_uid, media = self.add_obj("Media", use_uid=True, uid_seed=f"media:{asset.file_id}")
        norm_abs = _format_native_path(abs_path)

        vs_id = None
        vms_id = None
        as_id = None
        ams_id = None
        clips_for_mc: list[str] = []

        is_image = asset.kind == "image"
        has_video = asset.kind in ("video", "image")
        dur_ticks = STILL_DURATION_TICKS if is_image else max(1, _sec_to_ticks(asset.duration_s))

        if has_video:
            vs_id, vs = self.add_obj("VideoStream")
            if is_image:
                _el(vs, "IsStill", "true")
                _el(vs, "IsContinuousTime", "true")
                _el(vs, "FrameRate", self.tpf)
            else:
                _el(vs, "FrameRate", _ticks_per_frame(asset.fps or self.fps))
            _el(vs, "FrameRect", f"0,0,{asset.width or self.width},{asset.height or self.height}")
            _el(vs, "Duration", dur_ticks)
            _el(vs, "AlphaType", "0" if is_image else "3")
            _el(vs, "FieldTypeIsUncertain", "true")
            _el(media, "VideoStream", ObjectRef=vs_id)

            vms_id, vms = self.add_obj("VideoMediaSource")
            ms = _el(vms, "MediaSource", Version="4")
            _el(ms, "Content", Version="10")
            _el(ms, "Media", ObjectURef=media_uid)
            _el(vms, "OriginalDuration", dur_ticks)

            vc_id, vc = self.add_obj("VideoClip")
            clip = _el(vc, "Clip", Version="18")
            _el(clip, "Source", ObjectRef=vms_id)
            _el(clip, "ClipID", _uid(f"mc-vclip:{asset.file_id}"))
            _el(clip, "InUse", "false")
            clips_for_mc.append(vc_id)

        if asset.has_audio:
            sample_rate = int(asset.sample_rate or AUDIO_SAMPLE_RATE)
            sample_ticks = max(1, TICKS_PER_SECOND // sample_rate)
            as_id, aus = self.add_obj("AudioStream")
            _el(aus, "FrameRate", sample_ticks)
            _el(aus, "SampleType", "7")
            _el(aus, "Duration", dur_ticks)
            _el(aus, "AudioChannelLayout", _channel_layout(asset.channels))
            _el(media, "AudioStream", ObjectRef=as_id)

            ams_id, ams = self.add_obj("AudioMediaSource")
            ms = _el(ams, "MediaSource", Version="4")
            _el(ms, "Content", Version="10")
            _el(ms, "Media", ObjectURef=media_uid)
            _el(ams, "OriginalDuration", dur_ticks)

            ac_id, ac = self.add_obj("AudioClip")
            clip = _el(ac, "Clip", Version="18")
            _el(clip, "Source", ObjectRef=ams_id)
            _el(clip, "ClipID", _uid(f"mc-aclip:{asset.file_id}"))
            _el(clip, "InUse", "false")
            sec_contents = _el(ac, "SecondaryContents", Version="1")
            for ch_idx in range(max(1, min(2, asset.channels))):
                sc_id, sc = self.add_obj("SecondaryContent")
                _el(sc, "Content", ObjectRef=ams_id)
                _el(sc, "ChannelIndex", ch_idx)
                _el(sec_contents, "SecondaryContentItem", Index=str(ch_idx), ObjectRef=sc_id)
            _el(ac, "AudioChannelLayout", _channel_layout(asset.channels))
            clips_for_mc.append(ac_id)

        _el(media, "FilePath", norm_abs)
        _el(media, "ActualMediaFilePath", norm_abs)
        if rel_path:
            _el(media, "RelativePath", rel_path.replace("\\", "/"))
        if is_image:
            _el(media, "Infinite", "true")
        _el(media, "ImplementationID", "1fa18bfa-255c-44b1-ad73-56bcd99fceaf")
        _el(media, "Title", asset.name)
        _el(media, "FileKey", _uid(f"filekey:{asset.file_id}"))
        _el(media, "ConformedAudioRate", self.audio_tpf if asset.has_audio else "9223372036854775807")

        log_id, log = self.add_obj("ClipLoggingInfo")
        _el(log, "ClipName", asset.name)
        _el(log, "MediaFrameRate", "9223372036854775807" if is_image else _ticks_per_frame(asset.fps or self.fps))

        mc_uid, mc = self.add_obj("MasterClip", use_uid=True, uid_seed=f"mc:{asset.file_id}")
        _el(mc, "LoggingInfo", ObjectRef=log_id)
        if asset.has_audio:
            mc_acc = self.emit_audio_component_chain(asset.channels)
            accs = _el(mc, "AudioComponentChains", Version="1")
            _el(accs, "AudioComponentChain", Index="0", ObjectRef=mc_acc)
        mc_clips = _el(mc, "Clips", Version="1")
        for idx, cid in enumerate(clips_for_mc):
            _el(mc_clips, "Clip", Index=str(idx), ObjectRef=cid)
        if asset.has_audio:
            ccgv_id = self.emit_channel_group_serializer(asset.channels)
            _el(mc, "AudioClipChannelGroups", ObjectRef=ccgv_id)
        _el(mc, "Name", asset.name)
        _el(mc, "DefMappingID", "0551e2a0-6da1-4691-800e-b3ded5ca94f7")
        _el(mc, "OriginatingProjectGuid", "00000000-0000-0000-0000-000000000000")
        _el(mc, "OriginatingMasterClipID", "00000000-0000-0000-0000-000000000000")
        _el(mc, "MasterClipChangeVersion", "1")

        return {
            "media_uid": media_uid,
            "mc_uid": mc_uid,
            "vms_id": vms_id,
            "ams_id": ams_id,
            "channels": asset.channels,
            "is_image": is_image,
        }

    def emit_clip_project_item(self, label: str, mc_uid: str, seed: str, color_idx: int = 1) -> str:
        cpi_uid, cpi = self.add_obj("ClipProjectItem", use_uid=True, uid_seed=f"cpi:{seed}")
        pi = _el(cpi, "ProjectItem", Version="1")
        node = _el(pi, "Node", Version="1")
        props = _el(node, "Properties", Version="1")
        _el(props, "Column.PropertyText.Label", f"BE.Prefs.LabelColors.{color_idx}")
        _el(node, "ID", self.alloc_node_id())
        _el(pi, "Name", label)
        _el(cpi, "MasterClip", ObjectURef=mc_uid)
        return cpi_uid

    def emit_bin(self, name: str, item_uids: list[str], seed: str) -> str | None:
        if not item_uids:
            return None
        bin_uid, bin_el = self.add_obj("BinProjectItem", use_uid=True, uid_seed=f"bin:{seed}")
        pi = _el(bin_el, "ProjectItem", Version="1")
        node = _el(pi, "Node", Version="1")
        _el(node, "ID", self.alloc_node_id())
        _el(pi, "Name", name)
        pic = _el(bin_el, "ProjectItemContainer", Version="1")
        items = _el(pic, "Items", Version="1")
        for idx, uid in enumerate(item_uids):
            _el(items, "Item", Index=str(idx), ObjectURef=uid)
        return bin_uid

    def emit_sequence_and_tracks(
        self,
        video_tracks: list[list[dict[str, Any]]],
        audio_tracks: list[list[dict[str, Any]]],
        total_ticks: int,
    ) -> str:
        """Emit VideoTrackGroup, AudioTrackGroup, Tracks, TrackItems, Sequence, and Sequence MasterClip."""
        seq_markers_id, seq_markers = self.add_obj("Markers")
        _el(seq_markers, "Node", Version="1")

        # Video tracks
        v_track_uids: list[str] = []
        if not video_tracks:
            video_tracks = [[]]
        for t_idx, items in enumerate(video_tracks):
            vt_uid, vt = self.add_obj("VideoClipTrack", use_uid=True, uid_seed=f"vtrack:{t_idx}")
            v_track_uids.append(vt_uid)
            ct = _el(vt, "ClipTrack", Version="2")
            tr = _el(ct, "Track", Version="3")
            node = _el(tr, "Node", Version="1")
            props = _el(node, "Properties", Version="1")
            _el(props, "MZ.SourceTrackNumber", str(t_idx))
            _el(props, "MZ.SourceTrackState", "0")
            if t_idx == 0:
                _el(props, "MZ.TrackTargeted", "1")
                _el(props, "TL.SQTrackExpanded", "1")
                _el(props, "TL.SQTrackExpandedHeight", "45")
            else:
                _el(props, "TL.SQTrackExpanded", "0")
                _el(props, "TL.SQTrackExpandedHeight", "25")
            _el(props, "TL.SQTrackShy", "0")
            _el(tr, "MediaType", VIDEO_MEDIA_TYPE)
            _el(tr, "Index", str(t_idx))
            _el(tr, "ID", str(t_idx + 1))
            _el(tr, "IsLocked", "false")
            _el(tr, "IsSyncLocked", "true")
            _el(tr, "IsMuted", "false")

            clip_items_el = _el(ct, "ClipItems", Version="3")
            if items:
                ti_list = _el(clip_items_el, "TrackItems", Version="1")
                for c_idx, item in enumerate(items):
                    ti_id = self._emit_video_track_item(item)
                    _el(ti_list, "TrackItem", Index=str(c_idx), ObjectRef=ti_id)
            _el(clip_items_el, "MediaType", VIDEO_MEDIA_TYPE)
            _el(clip_items_el, "Index", str(t_idx))

            trans_items = _el(ct, "TransitionItems", Version="3")
            _el(trans_items, "MediaType", VIDEO_MEDIA_TYPE)
            _el(trans_items, "Index", str(t_idx))

        vtg_id, vtg = self.add_obj("VideoTrackGroup")
        vtg_tg = _el(vtg, "TrackGroup", Version="1")
        vtg_tracks = _el(vtg_tg, "Tracks", Version="1")
        for idx, uid in enumerate(v_track_uids):
            _el(vtg_tracks, "Track", Index=str(idx), ObjectURef=uid)
        _el(vtg_tg, "FrameRate", self.tpf)
        _el(vtg_tg, "NextTrackID", str(len(v_track_uids) + 1))
        _el(vtg, "FrameRect", f"0,0,{self.width},{self.height}")
        _el(vtg, "PixelAspectRatio", "1,1")
        _el(vtg, "FieldType", "0")
        _el(vtg, "AllowLinearCompositing", "true")

        # Audio tracks
        a_track_uids: list[str] = []
        if not audio_tracks:
            audio_tracks = [[]]
        for t_idx, items in enumerate(audio_tracks):
            at_uid, at = self.add_obj("AudioClipTrack", use_uid=True, uid_seed=f"atrack:{t_idx}")
            a_track_uids.append(at_uid)
            ct = _el(at, "ClipTrack", Version="2")
            tr = _el(ct, "Track", Version="3")
            node = _el(tr, "Node", Version="1")
            props = _el(node, "Properties", Version="1")
            _el(props, "MZ.SourceTrackNumber", str(t_idx))
            _el(props, "MZ.SourceTrackState", "2" if t_idx == 0 else "0")
            if t_idx == 0:
                _el(props, "MZ.TrackTargeted", "1")
                _el(props, "TL.SQTrackExpanded", "1")
                _el(props, "TL.SQTrackExpandedHeight", "45")
            else:
                _el(props, "TL.SQTrackExpanded", "0")
                _el(props, "TL.SQTrackExpandedHeight", "25")
            _el(props, "TL.SQTrackShy", "0")
            _el(tr, "MediaType", AUDIO_MEDIA_TYPE)
            _el(tr, "Index", str(t_idx))
            _el(tr, "ID", str(t_idx + 2))
            _el(tr, "IsLocked", "false")
            _el(tr, "IsSyncLocked", "true")
            _el(tr, "IsMuted", "false")

            clip_items_el = _el(ct, "ClipItems", Version="3")
            if items:
                ti_list = _el(clip_items_el, "TrackItems", Version="1")
                for c_idx, item in enumerate(items):
                    ti_id = self._emit_audio_track_item(item)
                    _el(ti_list, "TrackItem", Index=str(c_idx), ObjectRef=ti_id)
            _el(clip_items_el, "MediaType", AUDIO_MEDIA_TYPE)
            _el(clip_items_el, "Index", str(t_idx))

            trans_items = _el(ct, "TransitionItems", Version="3")
            _el(trans_items, "MediaType", AUDIO_MEDIA_TYPE)
            _el(trans_items, "Index", str(t_idx))

            chain_id, pan_id = self.emit_audio_track_chain_and_panner()
            au_tr = _el(at, "AudioTrack", Version="11")
            co = _el(au_tr, "ComponentOwner", Version="1")
            _el(co, "Components", ObjectRef=chain_id)
            _el(au_tr, "Panner", ObjectRef=pan_id)
            _el(au_tr, "SubType", "1")
            _el(au_tr, "AutomationMode", "1")
            _el(au_tr, "Assign", "1")
            _el(au_tr, "ChannelType", "1")
            _el(au_tr, "FrameRate", self.audio_tpf)
            _el(au_tr, "NextPannerID", "4294967277")
            _el(au_tr, "Solo", "0")
            _el(au_tr, "MutedBySolo", "0")
            _el(au_tr, "ID", _uid(f"autrack-id:{t_idx}"))
            _el(at, "RecordChannel", "0")

        # AudioMixTrack + AudioTrackInlet
        inlet_id, inlet = self.add_obj("AudioTrackInlet")
        sources = _el(inlet, "Sources", Version="1")
        for idx, uid in enumerate(a_track_uids):
            _el(sources, "Source", Index=str(idx), ObjectURef=uid)
        _el(inlet, "ChannelType", "1")
        _el(inlet, "FrameRate", self.audio_tpf)
        _el(inlet, "AudioChannelLayout", _channel_layout(2))

        mix_chain_id, _ = self.emit_audio_track_chain_and_panner()
        def_pan_id, def_pan = self.add_obj("DefaultPanProcessor")
        _el(def_pan, "DefaultPannerOutputChannelType", "1")
        _el(def_pan, "DefaultPannerInputChannelType", "1")
        dpp = _el(def_pan, "PanProcessor", Version="2")
        dpac = _el(dpp, "AudioComponent", Version="2")
        dpcomp = _el(dpac, "Component", Version="3")
        _el(dpcomp, "Node", Version="1")
        _el(dpcomp, "Intrinsic", "false")
        _el(dpcomp, "Bypass", "false")
        _el(dpcomp, "ID", "4294967280")
        _el(dpac, "AudioComponentType", "0")
        _el(dpac, "FrameRate", self.audio_tpf)
        _el(dpac, "ChannelType", "1")

        mix_id, mix = self.add_obj("AudioMixTrack")
        m_au = _el(mix, "AudioTrack", Version="11")
        m_co = _el(m_au, "ComponentOwner", Version="1")
        _el(m_co, "Components", ObjectRef=mix_chain_id)
        _el(m_au, "Panner", ObjectRef=def_pan_id)
        _el(m_au, "SubType", "3")
        _el(m_au, "AutomationMode", "1")
        _el(m_au, "Assign", "0")
        _el(m_au, "ChannelType", "1")
        _el(m_au, "FrameRate", self.audio_tpf)
        _el(m_au, "NextPannerID", "4294967277")
        _el(m_au, "Solo", "0")
        _el(m_au, "MutedBySolo", "0")
        _el(m_au, "ID", _uid("mix-track"))
        m_tr = _el(mix, "Track", Version="3")
        m_node = _el(m_tr, "Node", Version="1")
        m_props = _el(m_node, "Properties", Version="1")
        _el(m_props, "TL.SQTrackAudioKeyframeStyle", "2")
        _el(m_props, "TL.SQTrackExpanded", "0")
        _el(m_props, "TL.SQTrackExpandedHeight", "25")
        _el(m_props, "TL.SQTrackShy", "0")
        _el(m_tr, "MediaType", AUDIO_MEDIA_TYPE)
        _el(m_tr, "Index", "0")
        _el(m_tr, "ID", "1")
        _el(m_tr, "IsLocked", "false")
        _el(m_tr, "IsSyncLocked", "true")
        _el(m_tr, "IsMuted", "false")
        _el(mix, "Inlet", ObjectRef=inlet_id)

        atg_id, atg = self.add_obj("AudioTrackGroup")
        atg_tg = _el(atg, "TrackGroup", Version="1")
        atg_tracks = _el(atg_tg, "Tracks", Version="1")
        for idx, uid in enumerate(a_track_uids):
            _el(atg_tracks, "Track", Index=str(idx), ObjectURef=uid)
        _el(atg_tg, "FrameRate", self.audio_tpf)
        _el(atg_tg, "NextTrackID", str(len(a_track_uids) + 2))
        _el(atg, "MasterTrack", ObjectRef=mix_id)
        _el(atg, "AutomationSafeFlags", "0")
        _el(atg, "ID", _uid("atg"))
        _el(atg, "NumAdaptiveChannels", "2")

        # Sequence
        seq = ET.Element("Sequence", ObjectUID=self.seq_uid, ClassID=CLASS_IDS["Sequence"][0], Version=CLASS_IDS["Sequence"][1])
        self.objects.append(seq)
        s_node = _el(seq, "Node", Version="1")
        s_props = _el(s_node, "Properties", Version="1")
        _el(s_props, "MZ.InPoint", str(NO_BOUNDARY_TICKS))
        _el(s_props, "MZ.OutPoint", str(NO_BOUNDARY_TICKS))
        _el(s_props, "MZ.WorkInPoint", "0")
        _el(s_props, "MZ.WorkOutPoint", str(max(self.tpf, total_ticks)))
        _el(s_props, "MZ.Sequence.AudioTimeDisplayFormat", "200")
        _el(s_props, "MZ.Sequence.PreviewFrameSizeWidth", str(self.width))
        _el(s_props, "MZ.Sequence.PreviewFrameSizeHeight", str(self.height))
        _el(s_props, "MZ.Sequence.VideoTimeDisplayFormat", "102")
        _el(s_props, "TL.SQAVDividerPosition", "0.5")
        _el(s_props, "TL.SQAudioVisibleBase", "0")
        _el(s_props, "TL.SQHeaderWidth", "236")
        _el(s_props, "TL.SQHideShyTracks", "0")
        _el(s_props, "TL.SQVideoVisibleBase", "0")
        _el(s_props, "TL.SQVisibleBaseTime", "0")

        pgc = _el(seq, "PersistentGroupContainer", Version="1")
        _el(pgc, "LinkContainer", Version="1")
        mo = _el(seq, "MarkerOwner", Version="1")
        _el(mo, "Markers", ObjectRef=seq_markers_id)

        tgs = _el(seq, "TrackGroups", Version="1")
        tg0 = _el(tgs, "TrackGroup", Version="1", Index="0")
        _el(tg0, "First", VIDEO_MEDIA_TYPE)
        _el(tg0, "Second", ObjectRef=vtg_id)
        tg1 = _el(tgs, "TrackGroup", Version="1", Index="1")
        _el(tg1, "First", AUDIO_MEDIA_TYPE)
        _el(tg1, "Second", ObjectRef=atg_id)
        _el(seq, "ID", "1")
        _el(seq, "Name", self.title)

        # Sequence MasterClip + ClipProjectItem so the Sequence appears in Project panel
        vss_id, vss = self.add_obj("VideoSequenceSource")
        v_ss = _el(vss, "SequenceSource", Version="4")
        _el(v_ss, "Content", Version="10")
        _el(v_ss, "Sequence", ObjectURef=self.seq_uid)
        _el(vss, "OriginalDuration", max(self.tpf, total_ticks))

        ass_id, ass = self.add_obj("AudioSequenceSource")
        a_ss = _el(ass, "SequenceSource", Version="4")
        _el(a_ss, "Content", Version="10")
        _el(a_ss, "Sequence", ObjectURef=self.seq_uid)
        _el(ass, "OriginalDuration", max(self.tpf, total_ticks))

        seq_vc_id, seq_vc = self.add_obj("VideoClip")
        vc_inner = _el(seq_vc, "Clip", Version="18")
        _el(vc_inner, "Source", ObjectRef=vss_id)
        _el(vc_inner, "ClipID", _uid("seq-vc"))
        _el(vc_inner, "InUse", "false")

        seq_ac_id, seq_ac = self.add_obj("AudioClip")
        ac_inner = _el(seq_ac, "Clip", Version="18")
        _el(ac_inner, "Source", ObjectRef=ass_id)
        _el(ac_inner, "ClipID", _uid("seq-ac"))
        _el(ac_inner, "InUse", "false")
        sec = _el(seq_ac, "SecondaryContents", Version="1")
        for ch_idx in (0, 1):
            sc_id, sc = self.add_obj("SecondaryContent")
            _el(sc, "Content", ObjectRef=ass_id)
            _el(sc, "ChannelIndex", ch_idx)
            _el(sec, "SecondaryContentItem", Index=str(ch_idx), ObjectRef=sc_id)
        _el(seq_ac, "AudioChannelLayout", _channel_layout(2))

        seq_log_id, seq_log = self.add_obj("ClipLoggingInfo")
        _el(seq_log, "ClipName", self.title)
        _el(seq_log, "MediaFrameRate", "9223372036854775807")

        seq_mc_uid, seq_mc = self.add_obj("MasterClip", use_uid=True, uid_seed=f"seq-mc:{self.title}")
        _el(seq_mc, "LoggingInfo", ObjectRef=seq_log_id)
        seq_mc_acc = self.emit_audio_component_chain(2)
        seq_accs = _el(seq_mc, "AudioComponentChains", Version="1")
        _el(seq_accs, "AudioComponentChain", Index="0", ObjectRef=seq_mc_acc)
        seq_clips = _el(seq_mc, "Clips", Version="1")
        _el(seq_clips, "Clip", Index="0", ObjectRef=seq_ac_id)
        _el(seq_clips, "Clip", Index="1", ObjectRef=seq_vc_id)
        _el(seq_mc, "AudioClipChannelGroups", ObjectRef=self.emit_channel_group_serializer(2))
        _el(seq_mc, "Name", self.title)
        _el(seq_mc, "MasterClipChangeVersion", "1")

        return self.emit_clip_project_item(self.title, seq_mc_uid, "seq-item", color_idx=5)

    def _emit_video_track_item(self, item: dict[str, Any]) -> str:
        meta = item["meta"]
        vc_id, vc = self.add_obj("VideoClip")
        clip = _el(vc, "Clip", Version="18")
        _el(clip, "Source", ObjectRef=meta["vms_id"])
        _el(clip, "ClipID", _uid(f"tl-vc:{item['uid_seed']}"))
        _el(clip, "InPoint", item["in_ticks"])
        _el(clip, "OutPoint", item["out_ticks"])
        speed = float(item.get("speed") or 1.0)
        if abs(speed - 1.0) > 1e-4:
            _el(clip, "PlaybackSpeed", f"{speed:.6f}".rstrip("0").rstrip("."))

        sub_id, sub = self.add_obj("SubClip")
        _el(sub, "Clip", ObjectRef=vc_id)
        _el(sub, "MasterClip", ObjectURef=meta["mc_uid"])
        _el(sub, "Name", item["label"])
        _el(sub, "OrigChGrp", "0")

        vcc_id = self.emit_video_component_chain()
        ti_id, vti = self.add_obj("VideoClipTrackItem")
        cti = _el(vti, "ClipTrackItem", Version="8")
        co = _el(cti, "ComponentOwner", Version="1")
        _el(co, "Components", ObjectRef=vcc_id)
        ti = _el(cti, "TrackItem", Version="3")
        _el(ti, "Start", item["start_ticks"])
        _el(ti, "End", item["end_ticks"])
        _el(cti, "SubClip", ObjectRef=sub_id)
        _el(vti, "FrameRect", f"0,0,{self.width},{self.height}")
        _el(vti, "PixelAspectRatio", "1,1")
        return ti_id

    def _emit_audio_track_item(self, item: dict[str, Any]) -> str:
        meta = item["meta"]
        channels = int(meta.get("channels") or 2)
        ac_id, ac = self.add_obj("AudioClip")
        clip = _el(ac, "Clip", Version="18")
        _el(clip, "Source", ObjectRef=meta["ams_id"])
        _el(clip, "ClipID", _uid(f"tl-ac:{item['uid_seed']}"))
        _el(clip, "InPoint", item["in_ticks"])
        _el(clip, "OutPoint", item["out_ticks"])
        speed = float(item.get("speed") or 1.0)
        if abs(speed - 1.0) > 1e-4:
            _el(clip, "PlaybackSpeed", f"{speed:.6f}".rstrip("0").rstrip("."))
        sec = _el(ac, "SecondaryContents", Version="1")
        for ch_idx in range(max(1, min(2, channels))):
            sc_id, sc = self.add_obj("SecondaryContent")
            _el(sc, "Content", ObjectRef=meta["ams_id"])
            _el(sc, "ChannelIndex", ch_idx)
            _el(sec, "SecondaryContentItem", Index=str(ch_idx), ObjectRef=sc_id)
        _el(ac, "AudioChannelLayout", _channel_layout(channels))

        sub_id, sub = self.add_obj("SubClip")
        _el(sub, "Clip", ObjectRef=ac_id)
        _el(sub, "MasterClip", ObjectURef=meta["mc_uid"])
        _el(sub, "Name", item["label"])
        _el(sub, "OrigChGrp", "0")

        acc_id = self.emit_audio_component_chain(channels)
        ti_id, ati = self.add_obj("AudioClipTrackItem")
        cti = _el(ati, "ClipTrackItem", Version="8")
        co = _el(cti, "ComponentOwner", Version="1")
        _el(co, "Components", ObjectRef=acc_id)
        ti = _el(cti, "TrackItem", Version="3")
        _el(ti, "Start", item["start_ticks"])
        _el(ti, "End", item["end_ticks"])
        _el(cti, "SubClip", ObjectRef=sub_id)
        _el(ati, "ID", _uid(f"ati-id:{item['uid_seed']}"))
        return ti_id

    def finalize(self, root_children_uids: list[str], proj_el: ET.Element) -> str:
        root_item = ET.Element(
            "RootProjectItem",
            ObjectUID=self.root_item_uid,
            ClassID=CLASS_IDS["RootProjectItem"][0],
            Version=CLASS_IDS["RootProjectItem"][1],
        )
        pi = _el(root_item, "ProjectItem", Version="1")
        node = _el(pi, "Node", Version="1")
        _el(node, "ID", "1000000")
        _el(pi, "Name", "Root Bin")
        pic = _el(root_item, "ProjectItemContainer", Version="1")
        items = _el(pic, "Items", Version="1")
        for idx, uid in enumerate(root_children_uids):
            _el(items, "Item", Index=str(idx), ObjectURef=uid)
        self.objects.append(root_item)

        _el(proj_el, "NextID", str(self._next_node_id + 10))
        for obj in self.objects:
            self.root.append(obj)

        return _serialize_project_xml(self.root)


def serialize_prproj(xml_text: str) -> bytes:
    """Compress PremiereData XML using the gzip header in the supplied Premiere sample.

    The real Premiere project supplied for comparison uses OS byte 0x0a.
    Python's gzip module writes the host OS value instead.
    """
    raw = xml_text.encode("utf-8")
    compressor = zlib.compressobj(6, zlib.DEFLATED, -zlib.MAX_WBITS)
    body = compressor.compress(raw) + compressor.flush()
    header = struct.pack("<2sBBIBB", b"\x1f\x8b", 8, 0, 0, 0, 10)
    trailer = struct.pack("<II", zlib.crc32(raw) & 0xFFFFFFFF, len(raw) & 0xFFFFFFFF)
    return header + body + trailer


def build_prproj_from_xmeml(
    xmeml_text: str,
    assets: list[Any],
    title: str,
    width: int,
    height: int,
    fps: float,
    path_for_asset,
) -> bytes:
    """Translate the exporter's frame based XMEML timeline into native Premiere objects.

    XMEML remains the shared timeline description during migration; the returned file
    is a native PremiereData project and does not require an XML import step.
    """
    xroot = ET.fromstring(xmeml_text)
    sequence = xroot.find("./project/children/sequence")
    if sequence is None:
        raise ValueError("The generated Premiere timeline is missing its sequence.")
    rate = sequence.find("rate")
    tb = int(rate.findtext("timebase", "24")) if rate is not None else 24
    ntsc = rate is not None and rate.findtext("ntsc") == "TRUE"
    timeline_fps = (tb * 1000 / 1001) if ntsc and tb == 24 else ((tb * 1000 / 1001) if ntsc and tb in (30, 60) else tb)
    if fps > 0:
        timeline_fps = fps
    width = int(sequence.findtext("./media/video/format/samplecharacteristics/width", str(width)))
    height = int(sequence.findtext("./media/video/format/samplecharacteristics/height", str(height)))
    frame_count = max(1, int(sequence.findtext("duration", "1")))

    b = _PrprojBuilder(title, width, height, timeline_fps)
    proj = b.emit_project_boilerplate()
    media_by_xid: dict[str, dict[str, Any]] = {}
    uid_by_asset: dict[str, str] = {}
    asset_by_path: dict[str, Any] = {}
    for asset in assets:
        source = Path(path_for_asset(asset))
        meta = b.emit_media_asset(asset, str(source), None)
        uid_by_asset[asset.file_id] = b.emit_clip_project_item(asset.name, meta["mc_uid"], asset.file_id)
        asset_by_path[source.as_posix()] = asset
        media_by_xid[asset.file_id] = meta

    # XMEML file ids use the same monotonic ids as the exporter registry.
    xid_asset = {f"file-{idx}": a for idx, a in enumerate(assets, 1)}
    video_tracks: list[list[dict[str, Any]]] = []
    audio_tracks: list[list[dict[str, Any]]] = []

    def convert_tracks(kind: str) -> list[list[dict[str, Any]]]:
        group = sequence.find(f"./media/{kind}")
        tracks: list[list[dict[str, Any]]] = []
        if group is None:
            return tracks
        for t_idx, track in enumerate(group.findall("track")):
            items = []
            cursor = 0
            for c_idx, ci in enumerate(track.findall("clipitem")):
                file_node = ci.find("file")
                xid = file_node.get("id") if file_node is not None else None
                asset = xid_asset.get(xid or "")
                if asset is None:
                    continue
                src_in = max(0, int(ci.findtext("in", "0")))
                src_out = max(src_in + 1, int(ci.findtext("out", str(src_in + 1))))
                speed_text = ci.findtext("./filter/effect[effectid='timeremap']/parameter[parameterid='speed']/value")
                speed = float(speed_text) / 100 if speed_text else 1.0
                start_text, end_text = int(ci.findtext("start", "-1")), int(ci.findtext("end", "-1"))
                span = max(1, int(round((src_out-src_in) / max(speed, 0.001))))
                start = start_text if start_text >= 0 else cursor
                end = end_text if end_text >= start else start + span
                cursor = max(cursor, end)
                items.append({
                    "meta": media_by_xid[asset.file_id],
                    "label": ci.findtext("name", asset.name),
                    "uid_seed": f"{kind}:{t_idx}:{c_idx}:{asset.file_id}",
                    "start_ticks": _frames_to_ticks(start, b.tpf),
                    "end_ticks": _frames_to_ticks(max(start + 1, end), b.tpf),
                    "in_ticks": _frames_to_ticks(src_in, _ticks_per_frame(asset.fps or timeline_fps)),
                    "out_ticks": _frames_to_ticks(src_out, _ticks_per_frame(asset.fps or timeline_fps)),
                    "speed": speed,
                })
            tracks.append(items)
        return tracks

    video_tracks = convert_tracks("video")
    audio_tracks = convert_tracks("audio")
    total_ticks = _frames_to_ticks(frame_count, b.tpf)
    seq_item = b.emit_sequence_and_tracks(video_tracks, audio_tracks, total_ticks)

    # Keep the familiar bin organization using all registered media and the sequence.
    categories: dict[str, list[str]] = {"01_Shots": [], "02_Audio": [], "03_Overlays": [], "04_Unused_Takes_and_Bin": [], "05_Cast_References": []}
    for asset in assets:
        target = {"shots": "01_Shots", "audio": "02_Audio", "overlays": "03_Overlays", "unused": "04_Unused_Takes_and_Bin", "bin": "04_Unused_Takes_and_Bin", "cast": "05_Cast_References"}.get(asset.category)
        if target:
            categories[target].append(uid_by_asset[asset.file_id])
    root_items = [seq_item]
    for name, uids in categories.items():
        bin_uid = b.emit_bin(name, uids, name)
        if bin_uid:
            root_items.append(bin_uid)
    xml = b.finalize(root_items, proj)
    return serialize_prproj(xml)
