"""Archive and restore only hash-identified official files for the local MuMu 0 installation."""
import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from installation import ADB, ACL_SHA, CATALOG_NAME, CATALOG_SHA, HERE, SERIAL, cache, check_local_adb
import language


DATA = HERE / "data"
PKG = (CATALOG_NAME, CATALOG_SHA)
TABLE = re.compile(r"m_[a-z0-9_]+")
KEY = re.compile(r"[A-Z2-7]{52}")


@dataclass(frozen=True)
class Asset:
    rel: str
    size: int
    sha: str
    cdn_filename: str


def exact(path, digest, size=None):
    if path.absolute() != path.resolve(strict=True) or not path.is_file():
        raise ValueError(f"Expected a regular local file: {path.name}")
    if size is not None and path.stat().st_size != size:
        raise ValueError(f"File size differs: {path.name}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"SHA-256 differs: {path.name}")
    return data


def inventory(snapshot):
    path = snapshot / "catalogs" / CATALOG_NAME
    document = json.loads(exact(path, CATALOG_SHA))
    rows = document["tables"]
    assets = []
    seen = set()
    for row in rows:
        name, key, size, url = (row[k] for k in ("table", "hash", "size", "url"))
        if not TABLE.fullmatch(name) or name in seen or not KEY.fullmatch(key):
            raise ValueError("Invalid or duplicate ordinary table")
        match = re.fullmatch(r"https://clientdata\.gl\.eternal\.channel\.or\.jp/prd-gl/assets/"
                             + name + r"/([A-Z2-7]{52}\.dat)", url)
        digest = base64.b32decode(key + "====")
        if not match or type(size) is not int or size <= 0 or base64.b32encode(digest).decode().rstrip("=") != key:
            raise ValueError(f"Invalid ordinary entry: {name}")
        seen.add(name)
        assets.append(Asset(f"tables/{name}/{key}.bytes", size, digest.hex(), match[1]))
    sqlite = list(cache._tables(document))
    if len(seen) != 581 or len(sqlite) != 7:
        raise ValueError("Unexpected number of ordinary tables or official SQLite databases")
    for table in sqlite:
        filename = table.cache_key + ".db"
        assets.append(Asset(f"sqlite_tables/{table.name}/{filename}", table.size, table.sha256, filename))
    return assets


def capture(snapshot, cdn, helper, dest=DATA):
    """Build a verified local archive from public resource files. Never replace an existing archive."""
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"An archive already exists at {dest}; use verify")
    assets = inventory(snapshot)
    name, lang = language.source(snapshot)
    if name != CATALOG_NAME:
        raise ValueError("Different catalog filename")
    native = exact(helper, ACL_SHA)
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=dest.parent) as tmp:
        staged = Path(tmp) / "data"
        for asset in assets:
            src = snapshot / asset.rel
            if not os.path.lexists(src) and cdn is not None:
                src = cdn / asset.cdn_filename
            content = exact(src, asset.sha, asset.size)
            path = staged / asset.rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        for entry in lang:
            path = staged / entry.path
            if entry.data is None:
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.write_bytes(entry.data)
        catalog = staged / "catalogs" / CATALOG_NAME
        catalog.parent.mkdir()
        catalog.write_bytes(exact(snapshot / "catalogs" / CATALOG_NAME, CATALOG_SHA))
        (staged / "acl_tool").write_bytes(native)
        verify(staged)
        # This candidate is Windows-only. MoveFileW refuses an existing destination.
        if os.name != "nt":
            raise RuntimeError("This archive is restricted to the local Windows installation")
        staged.rename(dest)


def verify(data):
    assets = inventory(data)
    for asset in assets:
        exact(data / asset.rel, asset.sha, asset.size)
    name, entries = language.source(data)
    if name != CATALOG_NAME:
        raise ValueError("Different catalog filename")
    exact(data / "acl_tool", ACL_SHA)
    print(f"Verified 581 ordinary tables, 7 official SQLite databases, and "
          f"{sum(entry.data is not None for entry in entries)} Simplified Chinese files.")
    return assets


def guard(restore, full=False):
    return restore.liveguard(stopped=True, full_hash=full)


def startup_assets(assets, include_fallback_inputs):
    if include_fallback_inputs:
        return assets
    # The successful native initialization selected seven prebuilt DBs and 574 ordinary tables.
    # Their seven alternate ordinary inputs are optional, even when absent on a healthy installation.
    sqlite_names = {a.rel.split("/")[1] for a in assets if a.rel.startswith("sqlite_tables/")}
    return [a for a in assets if not (a.rel.startswith("tables/") and a.rel.split("/")[1] in sqlite_names)]


def scan_assets(restore, assets):
    """Plan missing files only in native directories; unused fallback inputs may lack a directory."""
    optional_dirs = {"tables/" + a.rel.split("/")[1] for a in assets if a.rel.startswith("sqlite_tables/")}
    missing = []
    for group in language.chunks(assets, 24):
        rows = "\n".join(f"{a.rel} {a.size} {a.sha} {int(a.rel.rsplit('/', 1)[0] in optional_dirs)}" for a in group)
        script = guard(restore) + r'''
while read -r rel size digest optional; do
    folder=${rel%/*}
    kind=${rel%%/*}
    root="$1/$kind"
    dir="$1/$folder"
    [ -d "$root" ] && [ -x "$root" ] && [ ! -L "$root" ] && [ "$(realpath "$root")" = "$root" ] ||
        { echo "Missing or unsafe resource root: $kind (checking $folder)" >&2; exit 1; }
    if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then
        if [ "$optional" = 1 ]; then echo U; continue; fi
        echo "Missing required game-created directory: $folder" >&2; exit 1
    fi
    [ -d "$dir" ] && [ -x "$dir" ] && [ ! -L "$dir" ] && [ "$(realpath "$dir")" = "$dir" ] ||
        { echo "Unsafe table directory: $folder" >&2; exit 1; }
    target="$1/$rel"
    if [ -e "$target" ] || [ -L "$target" ]; then
        [ ! -L "$target" ] && [ -f "$target" ] && [ "$(stat -c %s "$target")" = "$size" ] &&
            [ "$(sha256sum -b "$target")" = "$digest" ] || { echo "Existing asset differs: $rel" >&2; exit 1; }
        echo P
    else
        echo M
    fi
done <<'MGA_VERIFIED_ASSETS'
''' + rows + "\nMGA_VERIFIED_ASSETS"
        states = restore.shell(script, *PKG).splitlines()
        if len(states) != len(group) or any(s not in {"P", "M", "U"} for s in states):
            raise RuntimeError("Incomplete device inventory")
        for asset, state in zip(group, states):
            if state == "M":
                missing.append(asset)
            elif state == "U":
                folder = asset.rel.rsplit("/", 1)[0]
                if folder not in optional_dirs:
                    raise RuntimeError(f"Unexpected missing required directory: {folder}")
                print(f"Skipped optional input; the game has not created directory {folder}")
    return missing


def install_asset(restore, data, asset):
    folder, filename = asset.rel.rsplit("/", 1)
    params = (*PKG, folder, filename, str(asset.size), asset.sha)
    directory = r'''
dir="$1/$4"; [ -d "$dir" ] && cd -P "$dir" && [ "$(pwd -P)" = "$dir" ] ||
    { echo "Missing or unsafe table directory: $4" >&2; exit 1; }
'''
    before_write = guard(restore) + directory
    tmp = restore.shell(before_write + 'mktemp "./.mga-asset-XXXXXXXX"', *params)
    if not re.fullmatch(r"\./\.mga-asset-[A-Za-z0-9]{8}", tmp):
        raise RuntimeError("Unexpected device staging filename")
    temp_name = tmp[2:]
    remote = f"{cache.MASTER_DIR}/{folder}/{temp_name}"
    try:
        restore.push(data / asset.rel, remote)
        state = restore.shell(before_write + r'''
size="$6"; digest="$7"; temp="./$8"; target="./$5"
verify() {
    [ ! -L "$1" ] && [ -f "$1" ] && [ "$(stat -c %s "$1")" = "$size" ] &&
        [ "$(sha256sum -b "$1")" = "$digest" ]
}
verify "$temp" || exit 1
chmod 0644 "$temp"
if ln -T "$temp" "$target"; then verify "$target" || exit 1; echo installed
elif verify "$target"; then echo present
else echo "Refused to replace existing official resource" >&2; exit 1; fi
''', *params, temp_name)
        if state not in {"installed", "present"}:
            raise RuntimeError("Unexpected publication result")
        return state
    finally:
        restore.shell(directory + '[ ! -L "./$8" ] && rm -f "./$8"', *params, temp_name)


def check_language_evidence(plan, current_language_catalog):
    catalog = "language_catalogs/" + language.LANG_CATALOG
    if not any(rel == "language_catalogs" or rel == catalog for rel in plan):
        return
    if current_language_catalog is None:
        raise ValueError("The primary catalog does not identify the current language catalog. "
                         "Obtain it again via the official game before restoring missing language metadata.")
    path = current_language_catalog.absolute()
    if path.name != language.LANG_CATALOG or DATA in path.parents:
        raise ValueError("Expected a separate, current official Simplified Chinese catalog")
    exact(path, language.LANG_CATALOG_SHA)


def target(apply, include_fallback_inputs, current_language_catalog):
    assets = startup_assets(verify(DATA), include_fallback_inputs)
    check_local_adb()
    restore = language.Restore(ADB, SERIAL, DATA, DATA / "acl_tool")
    restore.shell(guard(restore, full=True), *PKG)
    missing = scan_assets(restore, assets)
    language_plan = restore.preview()
    print(f"Missing ordinary/SQLite assets: {len(missing)}; missing language paths: {len(language_plan)}")
    for asset in missing:
        print("missing", asset.rel)
    if not apply:
        try:
            check_language_evidence(language_plan, None)
        except ValueError as error:
            print(f"Publication requires independent language metadata: {error}")
    if apply:
        check_language_evidence(language_plan, current_language_catalog)
        for asset in missing:
            print(install_asset(restore, DATA, asset), asset.rel)
        restore.apply(language_plan)
        if scan_assets(restore, assets):
            raise RuntimeError("Incomplete ordinary/SQLite readback")
        if restore.plan(restore.scan(cache.MASTER_DIR, live=True)):
            raise RuntimeError("Incomplete Simplified Chinese cache readback")
    restore.shell(guard(restore, full=True), *PKG)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    ingest = commands.add_parser("capture", help="Archive verified official assets on this PC")
    ingest.add_argument("--snapshot", type=Path, required=True)
    ingest.add_argument("--cdn-backup", type=Path)
    ingest.add_argument("--acl-tool", type=Path, required=True)
    commands.add_parser("verify", help="Verify the local archive; does not contact adb")
    preview = commands.add_parser("preview", help="Read-only comparison against the stopped local game")
    apply = commands.add_parser("apply", help="Restore missing official resources in the stopped local game")
    for cmd in (preview, apply):
        cmd.add_argument("--include-fallback-inputs", action="store_true",
                         help="Include the seven optional official .bytes inputs for native DB rebuilding")
    apply.add_argument("--current-language-catalog", type=Path,
                       help="Independent current official language catalog, required if missing on the device")
    args = parser.parse_args()
    try:
        if args.action == "capture":
            capture(args.snapshot.absolute(), args.cdn_backup.absolute() if args.cdn_backup else None,
                    args.acl_tool.absolute())
        elif args.action == "verify":
            verify(DATA)
        else:
            target(args.action == "apply", args.include_fallback_inputs,
                   getattr(args, "current_language_catalog", None))
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
