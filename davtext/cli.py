"""Command line: transcribe (or reuse words.json) and write all outputs; --test prints the timing table."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .captions import FPS, Word, build, report, to_srt
from .lua import build_lua, one_line


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="davtext-cli", description=__doc__)
    p.add_argument("input", help="audio/video file, or a words.json from a previous run")
    p.add_argument("--words", type=int, default=2, choices=range(1, 7), help="words per Text+ (1-6)")
    p.add_argument("--fps", default="24", choices=list(FPS), help="timeline frame rate")
    p.add_argument("--tc", default="01:00:00:00", help="timeline start timecode (';' before frames = drop-frame)")
    p.add_argument("--lang", default="auto", help="language code or auto")
    p.add_argument("--model", default="large-v3-turbo")
    p.add_argument("--out", default=".", help="output folder")
    p.add_argument("--test", action="store_true", help="print text, seconds and frames for every caption")
    a = p.parse_args(argv)

    src = Path(a.input)
    if not src.exists():
        p.error(f"{src} not found")
    if src.suffix.lower() == ".json":
        data = json.loads(src.read_text(encoding="utf-8"))
    else:
        from .transcribe import transcribe

        def progress(x: float, msg: str) -> None:
            print(f"\r{x * 100:5.1f}%  {msg:<45}", end="", file=sys.stderr, flush=True)

        data = transcribe(str(src), None if a.lang == "auto" else a.lang, a.model, progress)
        data.pop("audio")
        print(file=sys.stderr)

    words = [Word(w["word"], w["start"], w["end"]) for w in data["words"]]
    caps = build(words, a.words, a.fps, a.tc, data.get("language"))
    lua = build_lua(caps, a.fps, a.tc)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "resolve_textplus.lua").write_text(lua, encoding="utf-8")
    (out / "resolve_textplus_oneline.lua").write_text(one_line(lua), encoding="utf-8")
    (out / "captions.srt").write_text(to_srt(caps, a.fps), encoding="utf-8")
    if src.suffix.lower() != ".json":
        (out / "words.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.test:
        print(report(caps, a.fps, a.tc))
    print(f"Wrote {len(caps)} captions to {out.resolve()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
