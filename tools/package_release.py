"""Build the self-contained AnimeList v4.8 Windows release folder and zip.

Usage:
    python tools/package_release.py [--out <dir>] [--name <release-name>] [--clean]

The output is a folder containing AnimeList_v4.exe, date/ (local runtime data),
README.md and LICENSE. The zip wraps that folder so it can be extracted and run
directly.

By default personal data in date/ (watched list, username, plan) is kept as-is.
Pass --clean to remove personal data for public distribution:
  * local_data.json: plan = [], manual broadcast entries removed
  * user_data.json is omitted
  * app_state.json keeps only non-personal keys
"""
import argparse
import json
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "AnimeList_v4.exe"
DATE = ROOT / "date"
DOCS = ("README.md", "LICENSE")
DATA_FILES = (
    "local_data.json",
    "detail_main.json",
    "detail_extra.json",
    "history_date.json",
    "person_bench.json",
    "user_data.json",
    "app_state.json",
)
CLEAN_STATE_KEYS = ("ui_settings", "tip_mode", "broadcast_last_update", "progress", "archive_version")


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT.parent.parent))
    parser.add_argument("--name", default="AnimeList_v4_release")
    parser.add_argument("--clean", action="store_true", help="remove personal data for public releases")
    args = parser.parse_args()

    if not EXE.exists():
        raise SystemExit("AnimeList_v4.exe not found. Run tools/build.ps1 first.")
    if not DATE.exists():
        raise SystemExit("date folder not found. Run the app once or copy runtime data first.")

    out_root = Path(args.out).resolve()
    stage = out_root / args.name
    zip_path = out_root / (args.name + ".zip")

    if stage.exists():
        shutil.rmtree(stage)
    (stage / "date").mkdir(parents=True)

    shutil.copy2(EXE, stage / "AnimeList_v4.exe")
    for doc in DOCS:
        if (ROOT / doc).exists():
            shutil.copy2(ROOT / doc, stage / doc)

    if args.clean:
        for name in ("detail_main.json", "detail_extra.json", "history_date.json", "person_bench.json"):
            src = DATE / name
            if src.exists():
                shutil.copy2(src, stage / "date" / name)

        local = load_json(DATE / "local_data.json")
        local["plan"] = []
        local["broadcast"] = [x for x in (local.get("broadcast") or []) if not x.get("is_manual")]
        save_json(stage / "date" / "local_data.json", local)

        state = load_json(DATE / "app_state.json")
        clean_state = {k: state[k] for k in CLEAN_STATE_KEYS if k in state}
        save_json(stage / "date" / "app_state.json", clean_state)
    else:
        for name in DATA_FILES:
            src = DATE / name
            if src.exists():
                shutil.copy2(src, stage / "date" / name)

    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(out_root).as_posix())

    # Verification
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if args.clean:
            assert not any(n.endswith("user_data.json") for n in names)
            prefix = args.name + "/"
            local = json.loads(z.read(prefix + "date/local_data.json").decode("utf-8"))
            state = json.loads(z.read(prefix + "date/app_state.json").decode("utf-8"))
            assert local.get("plan") == []
            assert all(not x.get("is_manual") for x in local.get("broadcast") or [])
            assert "last_username" not in state

    print("Release folder:", stage)
    print("Zip:", zip_path)
    print("Zip size (MB):", round(zip_path.stat().st_size / 1024 / 1024, 2))
    print("Clean personal data:", bool(args.clean))
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            print(" ", name)


if __name__ == "__main__":
    main()
