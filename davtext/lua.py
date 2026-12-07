"""Generate the paste-into-Console Lua script for DaVinci Resolve (Free) 21.1.2+.

The Console has no io/require/loadfile/dofile, so all caption data is embedded.
Template rules (so the one-line variant stays valid): Lua 5.1 syntax, comments only on
their own line, never a `--` comment after code.
"""
from __future__ import annotations

from .captions import (
    FPS,
    MIN_DURATION,
    FramedCaption,
    parse_timecode,
    timecode_to_frames,
)

TEMPLATE = r'''-- DavinciText+ : Text+ captions for DaVinci Resolve 21.1.2+ (Free)
-- Paste into Workspace > Console, select Lua, press Enter.
-- Captions made for @FPS_LABEL@ fps, start timecode @START_TC@, @COUNT@ captions.
local TEMPLATE_NAME = "Text+"
local TRACK_NAME = "Captions"
local FPS_NUM = @FPS_NUM@
local FPS_DEN = @FPS_DEN@
local FPS_LABEL = "@FPS_LABEL@"
local START_TC = {@TC_H@, @TC_M@, @TC_S@, @TC_F@}
local BASE_FRAME = @BASE_FRAME@
local MIN_SECONDS = @MIN_SECONDS@
-- Each row: {start frame, end frame (exclusive), text}. Frames are relative to the start timecode.
local CAPTIONS = {
@ROWS@
}
local function say(msg) print("[captions] " .. msg) end
local function round(x) return math.floor(x + 0.5) end
local function exact_rate(r)
  for _, n in ipairs({24, 30, 48, 60, 120}) do
    if math.abs(r - n * 1000 / 1001) < 0.005 then return n * 1000 / 1001 end
  end
  return r
end
local function tc_to_frames(tc, rate, drop)
  local nom = round(rate)
  local frames = (tc[1] * 3600 + tc[2] * 60 + tc[3]) * nom + tc[4]
  if drop and math.abs(rate - nom) > 0.001 then
    local d = round(nom / 15)
    local minutes = tc[1] * 60 + tc[2]
    frames = frames - d * (minutes - math.floor(minutes / 10))
  end
  return frames
end
local function find_clip(folder, wanted)
  local function norm(s) return string.lower((string.gsub(tostring(s or ""), "^%s*(.-)%s*$", "%1"))) end
  for _, clip in ipairs(folder:GetClipList() or {}) do
    if norm(clip:GetName()) == norm(wanted) then return clip end
  end
  for _, sub in ipairs(folder:GetSubFolderList() or {}) do
    local hit = find_clip(sub, wanted)
    if hit then return hit end
  end
  return nil
end
local function text_tool(comp)
  for _, t in ipairs(comp:GetToolList(false, "TextPlus") or {}) do return t end
  return comp:FindTool("Template")
end
local function set_text(item, text)
  local comp = item:GetFusionCompByIndex(1)
  if not comp then return false, "no Fusion comp on item" end
  local tool = text_tool(comp)
  if not tool then return false, "no Text+ tool in comp" end
  pcall(function() tool:ConnectInput("StyledText", nil) end)
  tool:SetInput("StyledText", text)
  local again = text_tool(item:GetFusionCompByIndex(1))
  local got = again and again:GetInput("StyledText")
  if got ~= text then return false, "StyledText reads back as '" .. tostring(got) .. "'" end
  return true
end
local function main()
  local res = resolve or (Resolve and Resolve())
  if not res then say("ERROR: no 'resolve' object. Run this in Workspace > Console with Lua selected.") return end
  local project = res:GetProjectManager():GetCurrentProject()
  if not project then say("ERROR: no project is open.") return end
  local timeline = project:GetCurrentTimeline()
  if not timeline then say("ERROR: no timeline is open. Open your timeline in the Edit page and run again.") return end
  local pool = project:GetMediaPool()
  local template = find_clip(pool:GetRootFolder(), TEMPLATE_NAME)
  if not template then
    say("STOPPED: no Media Pool clip named \"" .. TEMPLATE_NAME .. "\" was found. Nothing was changed.")
    say("  1. Edit page > Effects > Titles: drag a Text+ onto any track of this timeline.")
    say("  2. Style it the way you want the captions to look (font, size, position).")
    say("  3. Stretch it to about 30 seconds so long captions always fit.")
    say("  4. Drag that clip from the timeline into the Media Pool and rename it exactly: " .. TEMPLATE_NAME)
    say("  5. Delete it from the timeline if you like, then paste and run this script again.")
    return
  end
  local made_for = FPS_NUM / FPS_DEN
  local rate_str = tostring(timeline:GetSetting("timelineFrameRate") or "")
  local rate = tonumber(string.match(rate_str, "[%d%.]+"))
  local drop = tostring(timeline:GetSetting("timelineDropFrameTimecode") or "0") == "1"
  local scale, base = 1, BASE_FRAME
  if not rate then
    say("WARNING: could not read the timeline frame rate ('" .. rate_str .. "'); assuming " .. FPS_LABEL .. " fps.")
  elseif math.abs(rate - made_for) > 0.001 then
    rate = exact_rate(rate)
    scale = rate / made_for
    base = tc_to_frames(START_TC, rate, drop)
    say("WARNING: timeline is " .. rate_str .. " fps but captions were made for " .. FPS_LABEL .. " fps. Rescaling all frames.")
    say("WARNING: for frame-exact results, regenerate the captions at " .. rate_str .. " fps.")
  end
  local tl_start = timeline:GetStartFrame()
  if tl_start and tl_start ~= base then
    say("WARNING: timeline starts at frame " .. tostring(tl_start) .. " but captions start at frame " .. base .. ". Check the start timecode you chose.")
  end
  local min_len = math.ceil(MIN_SECONDS * (rate or made_for) - 0.000001)
  local plan, prev_end = {}, -1
  for i, c in ipairs(CAPTIONS) do
    local s, e = round(c[1] * scale), round(c[2] * scale)
    if scale ~= 1 then
      if s < prev_end then s = prev_end end
      if e <= s then e = s + 1 end
      local nxt = CAPTIONS[i + 1] and round(CAPTIONS[i + 1][1] * scale) or math.huge
      if e - s < min_len then e = math.max(e, math.min(s + min_len, nxt)) end
    end
    plan[i] = {base + s, base + e, c[3]}
    prev_end = e
  end
  local tpl_frames = tonumber(template:GetClipProperty("Frames") or "")
  if tpl_frames then
    local too_long = 0
    for _, p in ipairs(plan) do if p[2] - p[1] > tpl_frames then too_long = too_long + 1 end end
    if too_long > 0 then say("WARNING: " .. too_long .. " captions are longer than the Text+ clip (" .. tpl_frames .. " frames). Make the Media Pool Text+ longer if they come out short.") end
  end
  local before = timeline:GetTrackCount("video")
  if not timeline:AddTrack("video") then say("ERROR: could not add a video track.") return end
  local track = timeline:GetTrackCount("video")
  if track ~= before + 1 then say("WARNING: expected new track V" .. (before + 1) .. ", got V" .. track .. ".") end
  pcall(function() timeline:SetTrackName("video", track, TRACK_NAME) end)
  local tl_rate = rate or made_for
  local clip_fps = tonumber(string.match(tostring(template:GetClipProperty("FPS") or ""), "[%d%.]+"))
  local k = 1
  if clip_fps and clip_fps > 0 then k = exact_rate(clip_fps) / tl_rate end
  if math.abs(k - 1) > 0.001 then
    say("NOTE: the Media Pool Text+ runs at " .. clip_fps .. " fps, the timeline at " .. rate_str .. " fps. Converting clip lengths.")
  end
  local function place(s, e)
    local want = e - s
    local src = math.max(1, round(want * k))
    local item, gs, ge
    for attempt = 1, 5 do
      local items = pool:AppendToTimeline({{mediaPoolItem = template, startFrame = 0, endFrame = src - 1, trackIndex = track, recordFrame = s}})
      item = items and items[1]
      if not item then return nil, nil, nil, "AppendToTimeline returned nothing" end
      gs, ge = round(item:GetStart()), round(item:GetEnd())
      local got = ge - gs
      if got == want or attempt == 5 or got <= 0 then break end
      if math.abs(src / got - k) > 0.05 * k then k = src / got end
      local nsrc = round(src * want / got)
      if nsrc == src then nsrc = src + ((got < want) and 1 or -1) end
      if not timeline:DeleteClips({item}, false) then break end
      src = math.max(1, nsrc)
    end
    return item, gs, ge
  end
  say("Placing " .. #plan .. " captions on new track V" .. track .. " ...")
  local placed, text_ok, mismatches, failures = 0, 0, {}, {}
  local items = {}
  for i, p in ipairs(plan) do
    local s, e, text = p[1], p[2], p[3]
    local ok, item, gs, ge, perr = pcall(place, s, e)
    if not ok then perr = item item = nil end
    if item then
      placed = placed + 1
      items[i] = item
      if gs ~= s or ge ~= e then
        table.insert(mismatches, "#" .. i .. " \"" .. text .. "\" wanted " .. s .. "-" .. e .. " got " .. gs .. "-" .. ge)
      end
    else
      table.insert(failures, "#" .. i .. " \"" .. text .. "\" not placed: " .. tostring(perr))
    end
    if i % 100 == 0 then say("  placed " .. i .. " / " .. #plan) end
  end
  say("Setting text ...")
  for i, p in ipairs(plan) do
    if items[i] then
      local ok, tok, terr = pcall(set_text, items[i], p[3])
      if ok and tok then text_ok = text_ok + 1
      else table.insert(failures, "#" .. i .. " text not set: " .. tostring(ok and terr or tok)) end
    end
  end
  say("placed " .. placed .. " of " .. #plan .. " | text set on " .. text_ok .. " | timing mismatches: " .. #mismatches)
  for i, m in ipairs(mismatches) do if i <= 50 then say("  mismatch " .. m) end end
  for i, f in ipairs(failures) do if i <= 50 then say("  problem " .. f) end end
  if #mismatches > 50 or #failures > 50 then say("  (only the first 50 of each are listed)") end
end
main()
'''


def lua_string(s: str) -> str:
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif o < 32 or o == 127:
            out.append(f"\\{o:03d}")
        else:
            out.append(ch)  # UTF-8 passes through untouched
    out.append('"')
    return "".join(out)


def build_lua(caps: list[FramedCaption], fps_key: str, start_tc: str) -> str:
    fps = FPS[fps_key]
    h, m, s, f, _ = parse_timecode(start_tc)
    rows = ",\n".join(f"{{{c.start_frame}, {c.end_frame}, {lua_string(c.text)}}}" for c in caps)
    values = {
        "FPS_NUM": str(fps.numerator), "FPS_DEN": str(fps.denominator), "FPS_LABEL": fps_key,
        "START_TC": start_tc.strip(), "TC_H": str(h), "TC_M": str(m), "TC_S": str(s), "TC_F": str(f),
        "BASE_FRAME": str(timecode_to_frames(start_tc, fps)), "MIN_SECONDS": repr(MIN_DURATION),
        "COUNT": str(len(caps)), "ROWS": rows,
    }
    out = TEMPLATE
    for k, v in values.items():  # ROWS goes last so caption text is never substituted
        out = out.replace(f"@{k}@", v)
    return out


def one_line(script: str) -> str:
    """Same script on a single line: drop full-line comments, join the rest with spaces."""
    return " ".join(line.strip() for line in script.splitlines() if line.strip() and not line.strip().startswith("--"))

