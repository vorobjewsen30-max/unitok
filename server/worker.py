"""Offline decoder. Run as a separate uid/container without network or account data."""

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

JOBS = Path(os.getenv("UNITOK_JOBS", "/jobs"))


def photo(src, d, head):
    with tempfile.TemporaryDirectory() as working:
        if head.startswith(b"\xff\xd8\xff"):
            fmt = "jpeg_pipe"
        elif head.startswith(b"\x89PNG\r\n\x1a\n"):
            fmt = "png_pipe"
        elif head.startswith(b"RIFF") and head[8:12] == b"WEBP":
            fmt = "webp_pipe"
        elif head[4:8] == b"ftyp" and head[8:12] in (
            b"heic",
            b"heix",
            b"mif1",
            b"avif",
            b"hevc",
        ):
            converted = Path(working) / "first.jpg"
            process(
                [
                    shutil.which("heif-convert") or "heif-convert",
                    "-q",
                    "96",
                    str(src),
                    str(converted),
                ],
                25,
            )
            src = converted if converted.exists() else next(Path(working).glob("first-*.jpg"))
            fmt = "jpeg_pipe"
        else:
            raise ValueError()
        v = next(s for s in probe(src, fmt)["streams"] if s["codec_type"] == "video")
        w, h = v["width"], v["height"]
        if not (w * h <= 40_000_000 and min(w, h) >= 24 and max(w, h) <= 16000):
            raise ValueError()
        avatar = (d / "avatar").is_file()
        if avatar and (w != h or w > 1024 or w < 64 or fmt != "jpeg_pipe"):
            raise ValueError()
        outputs = (
            (("avatar.jpg", 512, 3),) if avatar else (("main.jpg", 2160, 2), ("poster.jpg", 640, 4))
        )
        for name, limit, q in outputs:
            scale = f"scale=w='min(iw,{limit})':h='min(ih,{limit})':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
            process(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-protocol_whitelist",
                    "file",
                    "-threads",
                    "1",
                    "-f",
                    fmt,
                    "-i",
                    str(src),
                    "-frames:v",
                    "1",
                    "-map_metadata",
                    "-1",
                    "-map_chapters",
                    "-1",
                    "-vf",
                    scale,
                    "-threads",
                    "1",
                    "-q:v",
                    str(q),
                    str(d / name),
                ]
            )
    return {"kind": "avatar" if avatar else "photo", "duration": 0}


def process(cmd, timeout=15):
    return subprocess.run(
        cmd,
        check=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LANG": "C"},
    ).stdout


def probe(src, fmt):
    return json.loads(
        process(
            [
                "ffprobe",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                fmt,
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height,duration",
                "-of",
                "json",
                str(src),
            ]
        )
    )


def transform(d):
    src = d / "input"
    with src.open("rb") as f:
        head = f.read(40)
    if (d / "avatar").is_file() and not head.startswith(b"\xff\xd8\xff"):
        raise ValueError()
    if (
        head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"))
        or head[8:12] == b"WEBP"
        or (head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"avif", b"hevc"))
    ):
        return photo(src, d, head)
    if head.startswith(b"\x1aE\xdf\xa3"):
        fmt = "matroska"
    elif head[4:8] == b"ftyp":
        fmt = "mov"
    else:
        raise ValueError()
    meta = probe(src, fmt)
    v = next(s for s in meta["streams"] if s["codec_type"] == "video")
    sec = float(meta["format"]["duration"])
    if not (
        0.25 <= sec <= 120.1
        and v["width"] * v["height"] <= 9_000_000
        and 24 <= min(v["width"], v["height"])
        and max(v["width"], v["height"]) <= 4096
        and v["codec_name"] in ("h264", "hevc", "vp9", "vp8", "av1", "mpeg4")
    ):
        raise ValueError()
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-threads",
        "2",
        "-filter_threads",
        "2",
        "-protocol_whitelist",
        "file",
        "-f",
        fmt,
        "-i",
        str(src),
        "-t",
        "120",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-sn",
        "-dn",
        "-vf",
        "fps=30,scale=w='min(iw,1080)':h='min(ih,1920)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-threads",
        "2",
        "-crf",
        "23",
        "-maxrate",
        "4M",
        "-bufsize",
        "8M",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-ar",
        "44100",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        "-fs",
        "80000000",
        str(d / "main.mp4"),
    ]
    process(cmd, 180)
    duration = float(probe(d / "main.mp4", "mov")["format"]["duration"])
    if not math.isfinite(duration) or not 0.1 <= duration <= 120.2:
        raise ValueError()
    process(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(d / "main.mp4"),
            "-frames:v",
            "1",
            "-vf",
            "scale='min(iw,540)':-2",
            "-q:v",
            "4",
            str(d / "poster.jpg"),
        ]
    )
    return {"kind": "video", "duration": round(duration, 2)}


def run():
    JOBS.mkdir(parents=True, exist_ok=True)
    while True:
        (JOBS / "health").touch()
        for d in JOBS.iterdir():
            if not re.fullmatch(r"[a-f0-9]{32}", d.name) or not (d / "ready").is_file():
                continue
            try:
                (d / "ready").rename(d / "active")
                try:
                    result = transform(d)
                except Exception:
                    result = {"error": "invalid"}
                (d / "tmp").write_text(json.dumps(result))
                (d / "tmp").rename(d / "done")
            except OSError:
                pass
        time.sleep(0.2)


if __name__ == "__main__":
    run()
