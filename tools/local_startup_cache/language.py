"""Restore this installation’s verified Simplified Chinese tables with its native Android ACLs."""
import base64
from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile

from installation import APK_BYTES, ACL_SHA, CATALOG_SHA, PACKAGE, cache

LANG_CATALOG_SHA = "96c068ac699bd73f5525a6b66e946fc4fc375e212d6ffa1a15f791329dd73773"
LANG_CATALOG = "Y0y-A1DODuVyXOhbXHSlVNS3shL3Rw8GEEC-sOcJBuCmDTS-r2Kfexi066gye-U3y0QCs1N473_bk8D3oHLQog.json"
ROOTS = ("language_tables", "language_catalogs")
STAGE_BASE = cache.MASTER_DIR + "/.mga-lang-restore-"
WORK_BASE = "/data/local/tmp/mga-lang-transfer-"
GUARD = PACKAGE + cache._CHECK_CATALOG + r'''
[ "$(realpath "$1")" = "$1" ] && [ -d "$1" ] || exit 1
'''


@dataclass(frozen=True)
class Entry:
    path: str
    data: bytes | None = None

    @property
    def digest(self):
        return hashlib.sha256(self.data).hexdigest() if self.data is not None else "-"


def source(snapshot):
    def read(rel):
        path = snapshot / rel
        if path.absolute() != path.resolve() or not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing or noncanonical source: {rel}")
        return path.read_bytes()
    master_files = list((snapshot / "catalogs").glob("*.json"))
    if len(master_files) != 1 or hashlib.sha256(read("catalogs/" + master_files[0].name)).hexdigest() != CATALOG_SHA:
        raise ValueError("Source belongs to another primary master catalog")
    catrel = "language_catalogs/" + LANG_CATALOG
    cat = read(catrel)
    if hashlib.sha256(cat).hexdigest() != LANG_CATALOG_SHA:
        raise ValueError("Snapshot language catalog does not match the successful login")
    rows = json.loads(cat)["tables"]
    entries = [Entry(r) for r in ROOTS] + [Entry(catrel, cat)]
    names = set()
    for row in rows:
        name, key, url = (row[k] for k in ("table", "hash", "url"))
        if (not re.fullmatch(r"m_[a-z0-9_]+", name) or name in names
                or not re.fullmatch(r"[A-Z2-7]{52}", key)
                or not re.fullmatch(r"https://clientdata\.gl\.eternal\.channel\.or\.jp/prd-gl/language_assets/sc/"
                                    + name + r"/[A-Z2-7]{52}\.json", url)):
            raise ValueError("Invalid, duplicate or non-Simplified-Chinese catalog row")
        names.add(name)
        directory = "language_tables/" + name
        rel = directory + "/" + key + ".json"
        payload = read(rel)
        actual = base64.b32encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
        if actual != key or len(payload) != row["size"]:
            raise ValueError("Snapshot bytes do not match the language catalog: " + name)
        entries.extend((Entry(directory), Entry(rel, payload)))
    if len(names) != 140:
        raise ValueError("Unexpected number of language tables")
    expected = {e.path for e in entries}
    actual = {root for root in ROOTS}
    for root in ROOTS:
        actual.update(item.relative_to(snapshot).as_posix() for item in (snapshot / root).rglob("*"))
    if expected != actual:
        raise ValueError("Successful snapshot has unexpected files or directories")
    return master_files[0].name, entries


def chunks(items, size=18):
    return [items[i:i+size] for i in range(0, len(items), size)]


class Restore:
    def __init__(self, adb, serial, snapshot, helper):
        self.adb, self.serial, self.helper = adb, serial, helper
        basename, self.entries = source(snapshot)
        self.catalog = (basename, CATALOG_SHA)
        self.profile = self.shell(PACKAGE + 'printf "%s" "$profile"')
        if self.profile not in ("original", "play_20261126"):
            raise RuntimeError("Unexpected package identity")

    def shell(self, script, *params):
        return cache._shell(self.adb, self.serial, script, *params).decode("ascii").strip()

    def liveguard(self, stopped=False, full_hash=False):
        script = GUARD + f'[ "$profile" = {shlex.quote(self.profile)} ] || exit 1\n'
        if full_hash:
            script += APK_BYTES
        if stopped:
            script += cache._CHECK_STOPPED
        return script + r'''
langcat="$1/language_catalogs"
if [ -e "$langcat" ] || [ -L "$langcat" ]; then
    [ ! -L "$langcat" ] && [ -d "$langcat" ] && [ "$(realpath "$langcat")" = "$langcat" ] || exit 1
    for item in "$langcat"/*.json; do
        if [ -e "$item" ] || [ -L "$item" ]; then
            [ "${item##*/}" = "''' + LANG_CATALOG + r'''" ] && [ ! -L "$item" ] &&
            [ -f "$item" ] && [ "$(sha256sum -b "$item")" = "''' + LANG_CATALOG_SHA + r'''" ] ||
                { echo "Device has another language catalog" >&2; exit 1; }
        fi
    done
fi
'''

    def scan(self, base, live=False):
        states = {}
        for group in chunks(self.entries):
            data = "\n".join(f"{'D' if e.data is None else 'F'} {e.path} "
                             f"{0 if e.data is None else len(e.data)} {e.digest}" for e in group)
            pre = self.liveguard() if live else ""
            script = pre + r'''
base="$4"
[ -d "$base" ] && [ "$(realpath "$base")" = "$base" ] || exit 1
while read -r kind rel bytes digest; do
    p="$base/$rel"; a="$p"
    while [ "$a" != "$base" ]; do
        if [ -L "$a" ]; then echo "Symlink in expected cache path" >&2; exit 1; fi
        if [ "$a" != "$p" ] && [ -e "$a" ] && [ ! -d "$a" ]; then
            echo "Nondirectory ancestor in cache" >&2; exit 1
        fi
        a=${a%/*}
    done
    if [ ! -e "$p" ]; then echo "M $rel"; continue; fi
    [ "$(realpath "$p")" = "$p" ] || exit 1
    if [ "$kind" = D ]; then [ -d "$p" ] || exit 1
    else
        [ -f "$p" ] && [ "$(stat -c %s "$p")" = "$bytes" ] &&
        [ "$(sha256sum -b "$p")" = "$digest" ] || { echo "Device data differs: $rel" >&2; exit 1; }
    fi
    echo "P $rel"
done <<'SNAPSHOT_ROWS'
''' + data + "\nSNAPSHOT_ROWS"
            result = self.shell(script, *self.catalog, base).splitlines()
            for line in result:
                state, rel = line.split(" ",1)
                if state not in ("M","P") or rel in states:
                    raise RuntimeError("Unexpected device response")
                states[rel]=state
        if set(states) != {e.path for e in self.entries}:
            raise RuntimeError("Device verification incomplete")
        return states

    def plan(self, states):
        selected = []
        for root in ROOTS:
            for e in sorted(self.entries, key=lambda x: (x.path.count("/"),x.path)):
                if e.path.split("/")[0] != root or states[e.path] != "M":
                    continue
                if not any(e.path.startswith(parent + "/") for parent in selected):
                    selected.append(e.path)
        return selected

    def preview(self):
        self.shell(self.liveguard(full_hash=True), *self.catalog)
        states = self.scan(cache.MASTER_DIR, live=True)
        planned = self.plan(states)
        running = self.shell(cache._GAME_PROCESSES + 'p=$(game_processes); if [ -n "$p" ]; then echo running; else echo stopped; fi')
        files = [e for e in self.entries if e.data is not None]
        print(f"game={running} locale=sc table_count=140 existing_files={sum(states[e.path]=='P' for e in files)} "
              f"missing_files={sum(states[e.path]=='M' for e in files)} bytes={sum(len(e.data) for e in files)}")
        print("planned no-replace destinations:", *planned, sep="\n")
        return planned

    def push(self, local, remote, expected=None):
        digest = hashlib.sha256(local.read_bytes()).hexdigest()
        if expected is not None and digest != expected:
            raise RuntimeError("Source SHA-256 differs from verified archive")
        subprocess.run([self.adb,"-s",self.serial,"push",str(local),remote],stdin=subprocess.DEVNULL,
                       check=True,capture_output=True,timeout=90)
        if self.shell('sha256sum -b "$2"',remote)!=digest:
            raise RuntimeError("Transport SHA-256 mismatch")

    def apply(self, planned):
        if not planned:
            print("Already complete")
            return
        self.shell(self.liveguard(stopped=True,full_hash=True),*self.catalog)
        stage = self.shell(self.liveguard(stopped=True)+'umask 077; mktemp -d "$1/.mga-lang-restore-XXXXXXXX"',*self.catalog)
        if not re.fullmatch(re.escape(STAGE_BASE)+r"[A-Za-z0-9]{8}",stage):
            raise RuntimeError("Unexpected stage path")
        work=None
        try:
            work=self.shell('umask 077; mktemp -d /data/local/tmp/mga-lang-transfer-XXXXXXXX')
            if not re.fullmatch(re.escape(WORK_BASE)+r"[A-Za-z0-9]{8}",work):
                work=None
                raise RuntimeError("Unexpected transfer path")
            with tempfile.TemporaryDirectory() as temp:
                pack=Path(temp)/"payload.tar"
                with tarfile.open(pack,"w",format=tarfile.USTAR_FORMAT) as tar:
                    for e in sorted(self.entries,key=lambda x:(x.path.count("/"),x.path)):
                        info=tarfile.TarInfo(e.path)
                        if e.data is None:
                            info.type,info.mode=tarfile.DIRTYPE,0o700
                            tar.addfile(info)
                        else:
                            info.mode,info.size=0o600,len(e.data)
                            tar.addfile(info,io.BytesIO(e.data))
                self.push(pack,work+"/payload.tar")
            self.push(self.helper, work+"/acl_tool", expected=ACL_SHA)
            self.shell(r'''
[ "$(realpath "$2")" = "$2" ] && [ "$(stat -c %u "$2")" = 2000 ] && [ -d "$2" ] || exit 1
chmod 0700 "$3/acl_tool"; cd -P "$2"; umask 077; tar -xf "$3/payload.tar"
''',stage,work)
            if set(self.scan(stage).values())!={"P"}:
                raise RuntimeError("Staged tree has missing files")
            chosen=[e for e in self.entries if any(e.path==r or e.path.startswith(r+"/") for r in planned)]
            chosen.sort(key=lambda e:(e.data is None,-e.path.count("/"),e.path))
            for group in chunks(chosen):
                commands="\n".join('"$3/acl_tool" '+("seal-dir" if e.data is None else "seal-file")+
                                   " "+shlex.quote(e.path) for e in group)
                self.shell('cd -P "$2"; [ "$(pwd -P)" = "$2" ];\n'+commands,stage,work)
            if self.plan(self.scan(cache.MASTER_DIR,live=True)) != planned:
                raise RuntimeError("Destination changed. Rerun preview.")
            for rel in planned:
                mode = "publish-dir" if next(e for e in chosen if e.path==rel).data is None else "publish-file"
                self.shell(self.liveguard(stopped=True)+r'''
parent="$1/${6%/*}"
case "$6" in */*) ;; *) parent="$1" ;; esac
[ -d "$parent" ] && [ "$(realpath "$parent")" = "$parent" ] || exit 1
cd -P "$4"; [ "$(pwd -P)" = "$4" ]; "$5/acl_tool" "$7" "$6" >&2
''',*self.catalog,stage,work,rel,mode)
                print("installed",rel,flush=True)
            if set(self.scan(cache.MASTER_DIR,live=True).values())!={"P"}:
                raise RuntimeError("Final cache has missing files")
            for group in chunks(chosen):
                checks="\n".join('"$5/acl_tool" '+("check-live-dir" if e.data is None else "check-live-file")+
                                " "+shlex.quote(e.path)+" >&2" for e in group)
                self.shell(self.liveguard(stopped=True)+'cd -P "$4"; [ "$(pwd -P)" = "$4" ];\n'+checks,
                           *self.catalog,stage,work)
            self.shell(self.liveguard(stopped=True,full_hash=True),*self.catalog)
            print("Verified all 141 files and effective named-game-UID ACLs on",len(chosen),"new objects")
        finally:
            # Only the freshly reserved, shell-owned staging and transfer directories are eligible.
            self.shell(r'''
dir="$2"; [ -d "$dir" ] && [ "$(realpath "$dir")" = "$dir" ] && [ "$(stat -c %u "$dir")" = 2000 ] || exit 1
case "$dir" in "$1"/.mga-lang-restore-????????) ;; *) exit 1;; esac
cd -P "$dir"; [ "$(pwd -P)" = "$dir" ]
find . -type d -exec chmod u+rwx '{}' ';'
find . -type f -exec rm -f '{}' ';'
find . -depth -mindepth 1 -type d -exec rmdir '{}' ';'
cd /; rmdir "$dir"
''',stage)
            if work:
                self.shell(r'''
dir="$2"; [ -d "$dir" ] && [ "$(realpath "$dir")" = "$dir" ] && [ "$(stat -c %u "$dir")" = 2000 ] || exit 1
case "$dir" in /data/local/tmp/mga-lang-transfer-????????) ;; *) exit 1;; esac
rm -f "$dir/payload.tar" "$dir/acl_tool"; rmdir "$dir"
''',work)
