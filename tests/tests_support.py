"""Shared test helpers: a fake `rclone` that stores its \"Drive\" beside itself."""

FAKE_RCLONE_SCRIPT = """#!/usr/bin/env python3
import hashlib, json, pathlib, shutil, sys

state_root = pathlib.Path(sys.argv[0]).resolve().parent / "fake_drive"
log_file = pathlib.Path(sys.argv[0]).resolve().parent / "rclone_calls.jsonl"
state_root.mkdir(parents=True, exist_ok=True)

args = [a for a in sys.argv[1:] if a != "0.0.0.0" and a != "--bind"]
# Strip flag pairs
clean = []
i = 0
while i < len(args):
    if args[i] in ("--drive-import-formats", "--drive-export-formats", "--tpslimit"):
        i += 2
        continue
    if args[i].startswith("--"):
        i += 1
        continue
    clean.append(args[i])
    i += 1

op = clean[0]
with log_file.open("a", encoding="utf-8") as lf:
    lf.write(json.dumps({"op": op, "args": clean[1:]}) + "\\n")

def resolve_remote(spec: str) -> pathlib.Path:
    _, _, rel = spec.partition(":")
    return state_root / rel.lstrip("/")

if op == "lsjson":
    target = resolve_remote(clean[1])
    if not target.exists():
        sys.stderr.write("directory not found\\n")
        sys.exit(3)
    meta_file = target / ".ids.json"
    ids = json.loads(meta_file.read_text()) if meta_file.exists() else {}
    items = []
    for p in sorted(target.iterdir()):
        if p.name.startswith("."):
            continue
        items.append({
            "Path": p.name,
            "Name": p.name,
            "Size": -1 if p.suffix in (".html", ".docx") else (0 if p.is_dir() else p.stat().st_size),
            "IsDir": p.is_dir(),
            "ID": ids.get(p.name, ""),
        })
    print(json.dumps(items))
elif op == "copyto":
    src = pathlib.Path(clean[1])
    dst = resolve_remote(clean[2])
    dst.parent.mkdir(parents=True, exist_ok=True)
    meta_file = dst.parent / ".ids.json"
    ids = json.loads(meta_file.read_text()) if meta_file.exists() else {}
    if dst.name not in ids:
        # Mint deterministic fake Drive ID once at creation; preserve across in-place updates
        ids[dst.name] = "drive_id_" + hashlib.sha1(str(dst).encode()).hexdigest()[:12]
        meta_file.write_text(json.dumps(ids))
    shutil.copyfile(src, dst)
elif op == "deletefile":
    resolve_remote(clean[1]).unlink()
else:
    sys.stderr.write(f"unsupported op {op}\\n")
    sys.exit(2)
"""
