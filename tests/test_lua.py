"""Runs the generated Lua under LuaJIT (Resolve's Lua) against a mock `resolve` API."""
import shutil
import subprocess

import pytest

from davtext.captions import Caption, to_frames
from davtext.lua import build_lua, one_line

LUAJIT = shutil.which("luajit")
pytestmark = pytest.mark.skipif(not LUAJIT, reason="luajit not installed (brew install luajit)")

# Minimal stand-in for Resolve's scripting objects. Sandboxed like the free Console:
# io/require/package/loadfile/dofile are nil while the script runs.
MOCK = r"""
local RATE, START, HAS_TEMPLATE, END_SKEW, CLIP_FPS, SHIFT = %s, %d, %s, %d, %s, %d
local placed = {}
local function tool() local t = {v = "Custom Title"}
  function t:SetInput(k, v) self.v = v end
  function t:GetInput(k) return self.v end
  function t:ConnectInput(k, v) return true end
  return t end
local template = {GetName = function() return "  text+ " end, GetClipProperty = function(_, k) if k == "FPS" then return CLIP_FPS end return "720" end}
local other = {GetName = function() return "Interview.mov" end}
local sub = {GetClipList = function() return HAS_TEMPLATE and {template, n = 1} or {n = 0} end, GetSubFolderList = function() return {n = 0} end}
local root = {GetClipList = function() return {other, n = 1} end, GetSubFolderList = function() return {sub, n = 1} end}
local tracks = 2
local timeline = {
  GetSetting = function(_, k) if k == "timelineFrameRate" then return RATE end return "0" end,
  GetStartFrame = function() return START end,
  GetTrackCount = function(_, kind) return tracks end,
  AddTrack = function(_, kind) tracks = tracks + 1 return true end,
  SetTrackName = function() return true end,
  DeleteClips = function(_, list)
    for i = #placed, 1, -1 do if placed[i].item == list[1] then table.remove(placed, i) end end
    return true
  end,
}
local pool = {GetRootFolder = function() return root end}
function pool:AppendToTimeline(infos)
  local i = infos[1]
  assert(i.mediaPoolItem == template and i.startFrame == 0 and i.trackIndex == 3)
  local t = tool()
  -- source frames are counted at the clip's own rate, like Resolve
  local len = math.floor((i.endFrame - i.startFrame + 1) * tonumber(RATE) / tonumber(CLIP_FPS) + 0.5)
  local comp = {FindTool = function(_, n) return n == "Template" and t or nil end, GetToolList = function() return {t, n = 1} end}
  local item = {
    GetStart = function() return i.recordFrame + SHIFT end,
    GetEnd = function() return i.recordFrame + SHIFT + len + END_SKEW end,
    GetFusionCompByIndex = function() return comp end,
  }
  table.insert(placed, {i.recordFrame, i.recordFrame + len, t, item = item})
  return {item}
end
local project = {GetCurrentTimeline = function() return timeline end, GetMediaPool = function() return pool end}
resolve = {GetProjectManager = function() return {GetCurrentProject = function() return project end} end}
local real_print = print
io, require, package, loadfile, dofile = nil, nil, nil, nil, nil
local chunk = assert(loadstring(SCRIPT))
chunk()
for _, p in ipairs(placed) do real_print(string.format("PLACED %%d %%d %%s", p[1], p[2], p[3].v)) end
"""


def run(script, rate="24", start=86400, has_template=True, end_skew=0, clip_fps=None, shift=0):
    clip = f'"{clip_fps or rate}"'
    mock = MOCK % (f'"{rate}"', start, "true" if has_template else "false", end_skew, clip, shift)
    prog = f"SCRIPT = [==========[{script}]==========]\n{mock}"
    r = subprocess.run([LUAJIT, "-"], input=prog, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def caps(fps="24"):
    return to_frames(
        [Caption("Hello there", 0.5, 1.2), Caption('He said "hi" \\ ok', 2.0, 2.6), Caption("naïve — café", 3.0, 3.1)],
        fps, "01:00:00:00",
    )


def placed(out):
    rows = [line.split(" ", 3) for line in out.splitlines() if line.startswith("PLACED ")]
    return [(int(a), int(b), t) for _, a, b, t in rows]


@pytest.mark.parametrize("variant", ["multi", "oneline"])
def test_places_every_caption_with_exact_frames_and_text(variant):
    c = caps()
    script = build_lua(c, "24", "01:00:00:00")
    if variant == "oneline":
        script = one_line(script)
        assert "\n" not in script
    out = run(script)
    assert "placed 3 of 3 | text set on 3 | timing mismatches: 0" in out
    assert placed(out) == [(x.record_start, x.record_end, x.text) for x in c]


def test_missing_template_stops_with_instructions_and_places_nothing():
    out = run(build_lua(caps(), "24", "01:00:00:00"), has_template=False)
    assert "STOPPED" in out and "rename it exactly: Text+" in out
    assert placed(out) == []


def test_length_error_from_resolve_is_self_corrected():
    c = caps()
    out = run(build_lua(c, "24", "01:00:00:00"), end_skew=1)  # Resolve makes every clip 1 frame too long
    assert "timing mismatches: 0" in out
    assert placed(out) == [(x.record_start, x.record_end - 1, x.text) for x in c]  # mock records pre-skew end


def test_uncorrectable_mismatch_is_reported():
    out = run(build_lua(caps(), "24", "01:00:00:00"), shift=1)  # Resolve lands every clip 1 frame late
    assert "timing mismatches: 3" in out and "mismatch #1" in out


def test_frame_rate_mismatch_rescales_and_warns():
    c = caps("24")
    out = run(build_lua(c, "24", "01:00:00:00"), rate="25", start=90000)
    assert "WARNING: timeline is 25 fps but captions were made for 24 fps" in out
    got = placed(out)
    # 0.5 s -> frame 12 @24 -> 12.5 -> 13 @25 on a 01:00:00:00 timeline (90000)
    assert got[0][0] == 90000 + 13
    for (s1, e1, _), (s2, _, _) in zip(got, got[1:]):
        assert e1 <= s2


def test_2997_timeline_matches():
    c = caps("29.97")
    out = run(build_lua(c, "29.97", "01:00:00:00"), rate="29.97", start=108000)
    assert "WARNING" not in out
    assert placed(out) == [(x.record_start, x.record_end, x.text) for x in c]


def test_start_timecode_mismatch_warns():
    out = run(build_lua(caps(), "24", "01:00:00:00"), start=0)
    assert "timeline starts at frame 0 but captions start at frame 86400" in out


@pytest.mark.parametrize("clip_fps", ["60", "30", "25", "23.976"])
def test_template_clip_at_other_frame_rate_still_gets_exact_lengths(clip_fps):
    # Regression: a 60 fps Text+ on a 24 fps timeline came out 0.4x long (source frames are clip-rate)
    c = to_frames([Caption(f"w{i}", i * 1.3, i * 1.3 + 0.37 + 0.11 * (i % 5)) for i in range(20)], "24", "01:00:00:00")
    out = run(build_lua(c, "24", "01:00:00:00"), clip_fps=clip_fps)
    assert "placed 20 of 20 | text set on 20 | timing mismatches: 0" in out
    assert placed(out) == [(x.record_start, x.record_end, x.text) for x in c]
