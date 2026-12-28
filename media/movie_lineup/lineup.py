#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
lineup.py - KAI Movie Studio : movie lineup builder (first module)

Scans a production folder, works out what shots/versions exist, orders them,
reports what is missing, and welds them into one playable lineup movie plus a
JSON/CSV manifest. Stdlib only (JSON, re, subprocess) - no installs needed.

WHY THIS EXISTS SEPARATELY
    The application (PySide6 UI, SQLite project, OTIO timeline) sits on top of
    exactly one primitive: "given roots, what is the story order, and what is the
    file behind each shot". That primitive is this file. Build it once, test it
    on real folders, and the UI simply renders what it returns.

TWO REAL NAMING SCHEMES (measured, not assumed)
    playblast : TTB_ANIM_EP03_S001_02.mov          (prefix, EP, S###[A], version)
    render    : ttb_ep03_sh001_lgt_v01.mov         (prefix, ep##, sh###[A], pass, v##)

SAFETY RULES BAKED IN
    - Source media is never modified, renamed or moved. Output goes to out_dir.
    - A "- Copy" duplicate is never allowed to win the version pick.
    - When several versions of a shot exist, the newest is used ONLY if you did
      not choose one, and the manifest marks it ASSUMED. Approval data supersedes.

USAGE
    python lineup.py list   --preset playblast
    python lineup.py list   --path "X:/TTB/EP03/For_Post/MOV/HD" --pattern render
    python lineup.py build  --preset debug_short
    python lineup.py build  --preset playblast --versions s001=02,s012=03
    python lineup.py build  --preset render --out-name ep03_color_v1
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "lineup_config.json")


# ------------------------------------------------------------------ config --

def load_config(path=CONFIG):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ----------------------------------------------------------------- parsing --

PATTERNS = {
    # TTB_ANIM_EP03_S001_02.mov  |  TTb_ANIM_EP03_S012A_03.mov
    "anim": re.compile(
        r"^(?P<prefix>[A-Za-z0-9_\-]+)[_\-]ep(?P<episode>\d+)[_\-]s(?P<shot>\d+)"
        r"(?P<sub>[A-Z]?)[_\-](?:v)?(?P<version>\d+)",
        re.IGNORECASE),
    # ttb_ep03_sh001_lgt_v01.mov
    "render": re.compile(
        r"^(?P<prefix>[A-Za-z0-9_\-]+?)[_\-]?ep(?P<episode>\d+)[_\-]sh(?P<shot>\d+)"
        r"(?P<sub>[A-Z]?)[_\-](?P<pass>[A-Za-z0-9]+)[_\-]v(?P<version>\d+)",
        re.IGNORECASE),
}


def parse_name(filename, pattern_key):
    """Return dict or None. Never guesses silently: unknown names are reported."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    m = PATTERNS[pattern_key].match(stem)
    if not m:
        return None
    d = m.groupdict()
    return {
        "file": filename,
        "name": os.path.basename(filename),
        "prefix": d.get("prefix", ""),
        "episode": int(d["episode"]),
        "shot": int(d["shot"]),
        "sub": (d.get("sub") or "").upper(),
        "pass": (d.get("pass") or "").lower(),
        "version": int(d["version"]),
    }


def shot_key(rec):
    """Story order: numeric shot, then letter suffix (S012A after S012)."""
    return (rec["shot"], rec["sub"], rec["pass"])


def shot_id(rec):
    return "s%03d%s" % (rec["shot"], rec["sub"].lower())


# -------------------------------------------------------------------- scan --

def video_files(root, exts, ignore_regexes):
    out = []
    if not os.path.isdir(root):
        return out, ["ROOT NOT FOUND: %s" % root]
    skipped = []
    for entry in sorted(os.listdir(root)):
        full = os.path.join(root, entry)
        if not os.path.isfile(full):
            continue
        if os.path.splitext(entry)[1].lower() not in exts:
            continue
        for rx in ignore_regexes:
            if re.search(rx, entry, re.IGNORECASE):
                skipped.append(entry)
                break
        else:
            out.append(full)
    return out, skipped


def scan(root, pattern_key, exts, ignore_regexes):
    files, skipped = video_files(root, exts, ignore_regexes)
    records, unparsed = [], []
    for f in files:
        rec = parse_name(f, pattern_key)
        if rec:
            records.append(rec)
        else:
            unparsed.append(os.path.basename(f))
    return {"records": records, "unparsed": unparsed,
            "skipped_duplicates": skipped, "root": root}


def group_by_shot(records):
    groups = {}
    for r in records:
        groups.setdefault(shot_id(r), []).append(r)
    for k in groups:
        groups[k].sort(key=lambda r: r["version"], reverse=True)
    return groups


def probe(path):
    """ffprobe one file. Cheap enough per clip; cached by the caller."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries",
           "stream=width,height,r_frame_rate,nb_frames,codec_name,pix_fmt",
           "-show_entries", "format=duration,size",
           "-of", "json", path]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        return {"error": p.stderr.decode(errors="replace").strip()[:300]}
    try:
        d = json.loads(p.stdout.decode(errors="replace") or "{}")
    except Exception as exc:
        return {"error": "probe parse failed: %s" % exc}
    st = (d.get("streams") or [{}])[0]
    fm = d.get("format") or {}
    fr = st.get("r_frame_rate", "0/0")
    try:
        num, den = fr.split("/")
        fps = round(float(num) / float(den), 3) if float(den) else 0.0
    except Exception:
        fps = 0.0
    return {
        "width": st.get("width"), "height": st.get("height"),
        "fps": fps, "frames": st.get("nb_frames"),
        "codec": st.get("codec_name"), "pix_fmt": st.get("pix_fmt"),
        "duration": round(float(fm.get("duration", 0) or 0), 3),
        "size_mb": round(float(fm.get("size", 0) or 0) / 1048576.0, 1),
    }


def detect_gaps(shot_ids, expected):
    """Numeric gaps only; lettered sub-shots (012A) never count as 'missing 12'."""
    present = set()
    for sid in shot_ids:
        m = re.match(r"s(\d+)([a-z]?)", sid)
        if m:
            present.add((int(m.group(1)), m.group(2)))
    if not expected:
        return []
    lo, hi = expected
    missing = []
    for n in range(lo, hi + 1):
        if (n, "") not in present:
            missing.append(n)
    return missing

# ------------------------------------------------------------------ lineup --

def pick_versions(groups, overrides):
    """
    Decide one record per shot.

    overrides: {'s001': 2} - explicit, always wins.
    Otherwise the highest version wins and is flagged ASSUMED.
    """
    chosen, notes = [], []
    for sid in sorted(groups, key=lambda s: (int(re.match(r"s(\d+)", s).group(1)),
                                             s[len(re.match(r's\d+', s).group(0)):])):
        recs = groups[sid]
        versions = [r["version"] for r in recs]
        over = overrides.get(sid)
        if over is not None:
            hit = [r for r in recs if r["version"] == over]
            if not hit:
                notes.append("%s: requested v%02d not found (have %s), using newest"
                             % (sid, over, versions))
                chosen.append((recs[0], "ASSUMED-newest"))
            else:
                chosen.append((hit[0], "EXPLICIT"))
        else:
            tag = "ASSUMED-newest" if len(recs) > 1 else "ONLY-ONE"
            chosen.append((recs[0], tag))
        if len(recs) > 1 and over is None:
            notes.append("%s: %d versions %s -> guessed v%02d"
                         % (sid, len(recs), versions, recs[0]["version"]))
    return chosen, notes


def conform_clip(src, dst, width, height, fps, crf, preset):
    """Normalise one clip to the lineup spec. Never touches the source."""
    vf = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
          "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,fps=%d,format=yuv420p"
          % (width, height, width, height, fps))
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", vf, "-an",
           "-c:v", "libx264", "-crf", str(crf), "-preset", preset, dst]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("conform failed on %s: %s"
                           % (os.path.basename(src),
                              p.stderr.decode(errors="replace")[-400:]))


def build_lineup(chosen, out_path, cfg, workdir, title=None, force_conform=False):
    """
    Two paths:
      FAST  - every clip already shares resolution/fps/pix_fmt/codec -> stream-copy
              concat, no re-encode, seconds instead of minutes.
      CONFORM - anything differs (real EP03 case: playblasts are a mix of 960x540
              and 1920x1080) -> normalise each clip, then stream-copy concat.
    Stream-copy concat on mismatched clips produces a broken file, so the check is
    mandatory, not a nicety.
    """
    W = cfg["conform"]["width"]
    H = cfg["conform"]["height"]
    FPS = cfg["conform"]["fps"]
    os.makedirs(workdir, exist_ok=True)

    def sig(path):
        i = probe(path)
        return (i.get("width"), i.get("height"), i.get("fps"),
                i.get("pix_fmt"), i.get("codec"))

    sigs = {sig(rec["file"]) for rec, _ in chosen}
    uniform = len(sigs) == 1
    conform = force_conform or not uniform

    print("")
    if conform:
        print("  source signatures: %d distinct -> conforming every clip to %dx%d@%d"
              % (len(sigs), W, H, FPS))
    else:
        print("  source signatures: identical -> stream-copy concat (no re-encode)")

    parts = []
    t0 = time.time()
    for i, (rec, tag) in enumerate(chosen, 1):
        if conform:
            dst = os.path.join(workdir, "%04d_%s_v%02d.mp4"
                                % (i, shot_id(rec), rec["version"]))
            conform_clip(rec["file"], dst, W, H, FPS, cfg["crf"], cfg["preset"])
        else:
            dst = rec["file"]
        parts.append(dst)
        print("  [%d/%d] %-10s v%02d  %s" % (i, len(chosen), shot_id(rec),
                                            rec["version"], os.path.basename(rec["file"])))

    listfile = os.path.join(workdir, "concat.txt")
    with open(listfile, "w", encoding="utf-8") as fh:
        for p in parts:
            fh.write("file '%s'\n" % p.replace("\\", "/"))

    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
           "-i", listfile, "-c:v", "copy", "-movflags", "+faststart", out_path]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("concat failed: %s" % p.stderr.decode(errors="replace")[-500:])
    print("  built in %.1fs (%s)" % (time.time() - t0,
                                     "conform" if conform else "stream-copy"))
    return out_path


# -------------------------------------------------------------------- main --

def resolve_source(args, cfg):
    if args.path:
        pattern = args.pattern or "render"
        return args.path, pattern, "custom"
    preset = args.preset or cfg.get("default_preset")
    if preset not in cfg["presets"]:
        sys.exit("unknown preset %r (have: %s)" % (preset, ", ".join(cfg["presets"])))
    p = cfg["presets"][preset]
    return p["root"], p["name_pattern"], preset


def cmd_list(args, cfg):
    root, pattern, preset = resolve_source(args, cfg)
    res = scan(root, pattern, cfg["video_exts"], cfg["ignore_name_regex"])
    groups = group_by_shot(res["records"])
    chosen, notes = pick_versions(groups, parse_versions(args.versions))

    print("")
    print("SOURCE : %s  [%s / %s]" % (root, preset, pattern))
    print("Clips  : %d parsed, %d unparsed, %d duplicates ignored"
          % (len(res["records"]), len(res["unparsed"]), len(res["skipped_duplicates"])))
    print("")
    print("%-8s %-8s %-6s %s" % ("SHOT", "VERSIONS", "PICK", "SOURCE FILE"))
    for rec, tag in chosen:
        vers = ",".join(str(v) for v in [r["version"] for r in groups[shot_id(rec)]])
        print("%-8s %-8s v%02d %-4s %s" % (shot_id(rec), vers, rec["version"], tag, rec["name"]))

    if res["unparsed"]:
        print("\nUNPARSED (ignored - naming does not match %r):" % pattern)
        for n in res["unparsed"][:20]:
            print("   " + n)
    if res["skipped_duplicates"]:
        print("\nIGNORED DUPLICATES (%d): %s"
              % (len(res["skipped_duplicates"]), ", ".join(res["skipped_duplicates"][:8])))

    exp = cfg.get("expected_shots")
    span = (exp["first"], exp["last"]) if exp else None
    missing = detect_gaps(list(groups), span)
    if exp:
        nums = sorted({r["shot"] for r in res["records"]})
        print("\nShot range present: %d..%d of expected %d..%d"
              % (min(nums) if nums else 0, max(nums) if nums else 0,
                 exp["first"], exp["last"]))
        if missing:
            print("MISSING SHOTS (%d): %s" % (len(missing),
                                             ", ".join(str(m) for m in missing)))
        else:
            print("MISSING SHOTS: none")
    if notes:
        print("\nVERSION NOTES (no approval data - newest was assumed):")
        for n in notes:
            print("   " + n)
    return 0


def cmd_build(args, cfg):
    root, pattern, preset = resolve_source(args, cfg)
    res = scan(root, pattern, cfg["video_exts"], cfg["ignore_name_regex"])
    groups = group_by_shot(res["records"])
    chosen, notes = pick_versions(groups, parse_versions(args.versions))
    if args.limit:
        chosen = chosen[:args.limit]

    out_dir = args.out_dir or cfg["out_dir"]
    os.makedirs(out_dir, exist_ok=True)
    stamp = args.out_name or ("lineup_%s_%s" % (preset, time.strftime("%Y%m%d_%H%M")))
    out_mov = os.path.join(out_dir, stamp + ".mov")
    workdir = os.path.join(out_dir, "_conform", stamp)

    print("")
    print("SOURCE : %s  [%s / %s]" % (root, preset, pattern))
    print("Clips  : %d  ->  %s" % (len(chosen), out_mov))

    cache = {}
    cache_path = cfg.get("probe_cache")
    if cache_path and os.path.isfile(cache_path):
        with open(cache_path, "r", encoding="utf-8") as fh:
            cache = json.load(fh)

    manifest = []
    for rec, tag in chosen:
        info = probe(rec["file"])
        manifest.append({
            "shot_id": shot_id(rec), "shot": rec["shot"], "sub": rec["sub"],
            "pass": rec["pass"], "version": rec["version"], "pick": tag,
            "name": rec["name"], "probe": info,
        })

    build_lineup(chosen, out_mov, cfg, workdir, stamp,
                 force_conform=getattr(args, "force_conform", False))

    info = probe(out_mov)
    exp = cfg.get("expected_shots")
    # Missing shots are a property of the SCAN, not of a truncated build.
    missing = detect_gaps(list(groups),
                          (exp["first"], exp["last"]) if exp else None)
    limited = bool(args.limit and args.limit < len(groups))

    json_path = os.path.join(out_dir, stamp + ".json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump({"preset": preset, "root": root, "pattern": pattern,
                   "output": out_mov, "probe": info,
                   "missing_shots": missing, "notes": notes,
                   "clips": manifest}, fh, indent=2)

    csv_path = os.path.join(out_dir, stamp + ".csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["order", "shot_id", "shot", "sub", "pass", "version", "pick",
                    "source_name", "width", "height", "fps", "frames", "duration_s"])
        for i, r in enumerate(manifest, 1):
            pb = r["probe"] if isinstance(r.get("probe"), dict) else {}
            w.writerow([i, r["shot_id"], r["shot"], r["sub"], r["pass"], r["version"],
                        r["pick"], r["name"], pb.get("width"), pb.get("height"),
                        pb.get("fps"), pb.get("frames"), pb.get("duration")])

    print("")
    print("LINEUP   : %s  (%.2fs, %.0f MB)"
          % (out_mov, info.get("duration", 0), info.get("size_mb", 0)))
    print("MANIFEST : %s" % json_path)
    print("CSV      : %s" % csv_path)
    if missing:
        print("MISSING  : %s" % (", ".join(str(m) for m in missing) if len(missing) <= 12
                                 else "%d shots (%s ...)" % (len(missing),
                                                             ", ".join(str(m) for m in missing[:12]))))
    if limited:
        print("LIMITED  : built first %d of %d scanned shots (test build)"
              % (len(chosen), len(groups)))
    if notes:
        print("NOTES    : %d version assumptions (see manifest)" % len(notes))
    print("\nOpen it to review. Source media was not touched.")
    return 0


def parse_versions(text):
    out = {}
    if not text:
        return out
    for part in text.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if "=" not in part:
            sys.exit("--versions expects shot=version pairs, e.g. s001=2")
        k, v = part.split("=", 1)
        k = k.strip()
        if not k.startswith("s"):
            k = "s" + k.rjust(3, "0")
        out[k] = int(v)
    return out


def main():
    ap = argparse.ArgumentParser(description="KAI Movie Studio lineup builder")
    ap.add_argument("mode", choices=["list", "build"])
    ap.add_argument("--preset", help="preset name from lineup_config.json")
    ap.add_argument("--path", help="override root folder")
    ap.add_argument("--pattern", choices=sorted(PATTERNS), help="naming scheme for --path")
    ap.add_argument("--out-dir")
    ap.add_argument("--out-name")
    ap.add_argument("--versions", help="explicit picks, e.g. s001=2,s012=3")
    ap.add_argument("--limit", type=int, default=0, help="first N shots only (testing)")
    ap.add_argument("--force-conform", action="store_true",
                    help="re-encode to the conform spec even if sources match")
    ap.add_argument("--config", default=CONFIG)
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.mode == "list":
        return cmd_list(args, cfg)
    return cmd_build(args, cfg)


if __name__ == "__main__":
    sys.exit(main())
