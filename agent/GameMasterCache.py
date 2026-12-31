import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


MASTER_DIR = "/storage/emulated/0/Android/data/com.bandainamcoent.gget_WW/files/master_data"
CDN_HOST = "clientdata.gl.eternal.channel.or.jp"
CATALOG_NAME = re.compile(r"[A-Za-z0-9_-]+\.json")


@dataclass(frozen=True)
class Table:
    name: str
    cache_key: str
    size: int
    sha256: str
    url: str


def _tables(document):
    entries = document.get("sqlite_databases") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("catalog 缺少 sqlite_databases 清单")
    tables = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("catalog 的表项格式无效")
        name = entry.get("table")
        key = entry.get("hash")
        size = entry.get("size")
        if not isinstance(name, str) or not re.fullmatch(r"m_[a-z0-9_]+", name):
            raise ValueError("catalog 的表名无效")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Z2-7]{52}", key):
            raise ValueError(f"{name} 的 SHA-256 Base32 格式无效")
        digest = base64.b32decode(key + "====")
        if base64.b32encode(digest).decode("ascii").rstrip("=") != key:
            raise ValueError(f"{name} 的 SHA-256 Base32 编码无效")
        url = f"https://{CDN_HOST}/prd-gl/assets/{name}/{key}.db"
        if entry.get("url") != url or type(size) is not int or size <= 0 or name in tables:
            raise ValueError(f"{name} 的下载地址、大小或唯一性校验失败")
        tables[name] = Table(name, key, size, digest.hex(), url)
    return tables.values()


class GameRunningDuringRepair(RuntimeError):
    """The game process reappeared while checking or publishing its cache."""


def _shell(adb, serial, script, *args):
    # adb shell forwards a command string through Android's shell.
    command = shlex.join(["sh", "-c", "set -eu\n" + script, "mga", MASTER_DIR, *args])
    result = subprocess.run(
        [os.fspath(adb), "-s", serial, "shell", "-T", command],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=90, check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        if detail in {"游戏仍在运行，请先退出游戏", "游戏已重新启动，停止发布缓存"}:
            raise GameRunningDuringRepair(detail)
        raise RuntimeError(f"设备缓存检查失败 ({result.returncode}): {detail}")
    return result.stdout


# Read only a single, regular catalog in the game's canonical external directory.
_CATALOG_DIR = r'''
catalog_dir="$1/catalogs"
[ "$(realpath "$catalog_dir")" = "$catalog_dir" ] && [ -d "$catalog_dir" ] &&
    [ -r "$catalog_dir" ] && [ -x "$catalog_dir" ] ||
    { echo "catalog 目录无效" >&2; exit 1; }
'''

_CATALOG = _CATALOG_DIR + r'''
single_catalog() {
    set -- "$catalog_dir"/*.json
    [ "$#" -eq 1 ] && [ -f "$1" ] && [ ! -L "$1" ] ||
        { echo "需要唯一的普通 catalog JSON 文件" >&2; return 1; }
    printf '%s' "$1"
}
catalog=$(single_catalog)
'''

_TABLE_DIR = r'''
table="$4"
dir="$1/sqlite_tables/$table"
cd -P "$dir" && [ "$(pwd -P)" = "$dir" ] ||
    { echo "游戏表目录不存在或路径无效: $table" >&2; exit 1; }
target="./$5.db"
size="$6"
digest="$7"
verify_file() {
    [ -f "$1" ] && [ ! -L "$1" ] &&
        [ "$(stat -c %s "$1")" = "$size" ] && [ "$(sha256sum -b "$1")" = "$digest" ]
}
'''

_PROBE = _TABLE_DIR + r'''
if [ -e "$target" ] || [ -L "$target" ]; then
    verify_file "$target" || { echo "现有表文件校验失败: $table" >&2; exit 1; }
    echo present
else
    echo missing
fi
'''

_CHECK_CATALOG = _CATALOG + r'''
[ "${catalog##*/}" = "$2" ] && [ "$(sha256sum -b "$catalog")" = "$3" ] ||
    { echo "游戏 catalog 已变化，请重新检查" >&2; exit 1; }
'''

_GAME_PROCESSES = r'''
game_processes() {
    processes=$(ps -A -o ARGS) || exit 1
    [ -n "$processes" ] || { echo "无法读取 Android 进程列表" >&2; exit 1; }
    printf '%s\n' "$processes" | while read -r process args; do
        case "$process" in
            com.bandainamcoent.gget_WW|com.bandainamcoent.gget_WW:*) echo "$process" ;;
        esac
    done
}
'''

_WAIT_STOPPED = _GAME_PROCESSES + r'''
attempt=0
while true; do
    running=$(game_processes)
    [ -z "$running" ] && break
    [ "$attempt" -lt 5 ] || { echo "游戏仍在运行，请先退出游戏" >&2; exit 1; }
    attempt=$((attempt+1))
    sleep 1
done
'''

_CHECK_STOPPED = _GAME_PROCESSES + r'''
running=$(game_processes)
[ -z "$running" ] || { echo "游戏已重新启动，停止发布缓存" >&2; exit 1; }
'''

_STAGE = _TABLE_DIR + _CHECK_CATALOG + _CHECK_STOPPED + 'mktemp "./.mga-master-XXXXXXXX"'

_INSTALL = _TABLE_DIR + r'''
temp="./$8"
verify_file "$temp" || { echo "传输后表文件校验失败: $table" >&2; exit 1; }
chmod 0644 "$temp"
''' + _CHECK_CATALOG + _CHECK_STOPPED + r'''
# A hard link publishes complete bytes atomically and fails if the game won the race.
if ln -T "$temp" "$target"; then
    echo installed
elif verify_file "$target"; then
    echo present
else
    echo "无法安全安装表: $table" >&2
    exit 1
fi
'''


def _download(table):
    path = table.url.removeprefix(f"https://{CDN_HOST}")
    connection = http.client.HTTPSConnection(CDN_HOST, timeout=30)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{table.name} 官方 CDN 返回 HTTP {response.status}")
        data = response.read(table.size + 1)
    except (OSError, http.client.HTTPException):
        # Windows curl also supports the system's proxy and certificate configuration.
        curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
        if not curl:
            raise
        data = subprocess.run(
            [curl, "-q", "--fail", "--silent", "--show-error", "--proto", "=https",
             "--max-time", "60", "--max-filesize", str(table.size), table.url],
            capture_output=True, check=True, timeout=65,
        ).stdout
    finally:
        connection.close()
    if len(data) != table.size or hashlib.sha256(data).hexdigest() != table.sha256:
        raise ValueError(f"{table.name} 的官方 CDN 下载内容未通过大小或 SHA-256 校验")
    return data


def _install(adb, serial, args, table, source):
    # Push preserves the source mtime and uses adb sync's binary transfer on Windows.
    relative = _shell(adb, serial, _STAGE, *args).strip().decode("ascii")
    if not re.fullmatch(r"\./\.mga-master-[a-zA-Z0-9]{8}", relative):
        raise RuntimeError(f"{table.name} 暂存路径无效")
    name = relative[2:]
    remote = f"{MASTER_DIR}/sqlite_tables/{table.name}/{name}"
    try:
        result = subprocess.run(
            [os.fspath(adb), "-s", serial, "push", os.fspath(source), remote],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=90, check=False,
        )
        if result.returncode:
            raise RuntimeError(f"adb push 失败: {result.stderr.decode('utf-8', 'replace').strip()}")
        return _shell(adb, serial, _INSTALL, *args, name).strip()
    finally:
        _shell(adb, serial, _TABLE_DIR + 'rm -f "./$8"', *args, name)


def _verified_local(path, table):
    try:
        return (path.is_file() and not path.is_symlink() and path.stat().st_size == table.size
                and hashlib.sha256(path.read_bytes()).hexdigest() == table.sha256)
    except OSError:
        return False


def _source_file(table, temp_dir, backup_dir):
    name = table.cache_key + ".db"
    if backup_dir is not None:
        backup = Path(backup_dir) / name
        if _verified_local(backup, table):
            return backup
    cache_dir = Path(tempfile.gettempdir()).resolve() / "MGA-master-sqlite-cache"
    cached = cache_dir / name
    try:
        cache_dir.mkdir(mode=0o700, exist_ok=True)
        if cache_dir.resolve(strict=True) != cache_dir or not cache_dir.is_dir():
            raise OSError("缓存目录不是普通目录")
        if _verified_local(cached, table):
            return cached
    except (OSError, RuntimeError):
        cache_dir = None
    data = _download(table)
    if cache_dir is not None:
        staged = None
        try:
            with tempfile.NamedTemporaryFile(dir=cache_dir, prefix=".download-", delete=False) as output:
                staged = Path(output.name)
                output.write(data)
            if _verified_local(staged, table):
                os.replace(staged, cached)
                return cached
        except OSError:
            pass  # A locked or unwritable local cache must not block device recovery.
        finally:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
    source = Path(temp_dir) / name
    source.write_bytes(data)
    return source


def restore_game_master_cache(adb_path, serial, *, backup_dir=None):
    """Verify the active external SQLite cache and return the number of files added."""
    if not isinstance(serial, str) or not serial.strip():
        raise ValueError("需要明确指定 adb 设备")
    _shell(adb_path, serial, _WAIT_STOPPED)
    # MuMu's Windows adb translates shell stdout. Base64 preserves the catalog bytes.
    payload = _shell(adb_path, serial, _CATALOG + 'printf "%s\\n" "${catalog##*/}"; base64 "$catalog"')
    raw_name, separator, encoded = payload.partition(b"\n")
    name = raw_name.removesuffix(b"\r").decode("ascii")
    if not separator or not CATALOG_NAME.fullmatch(name):
        raise ValueError("游戏 catalog 文件名无效")
    raw_catalog = base64.b64decode(b"".join(encoded.split()), validate=True)
    catalog_hash = hashlib.sha256(raw_catalog).hexdigest()
    missing = []
    for table in _tables(json.loads(raw_catalog)):
        args = (name, catalog_hash, table.name, table.cache_key, str(table.size), table.sha256)
        status = _shell(adb_path, serial, _PROBE, *args).strip()
        if status == b"missing":
            missing.append((table, args))
        elif status != b"present":
            raise RuntimeError(f"无法确认 {table.name} 缓存状态")

    installed = 0
    if missing:
        with tempfile.TemporaryDirectory(prefix="mga-master-") as temp_dir:
            for table, args in missing:
                source = _source_file(table, temp_dir, backup_dir)
                status = _install(adb_path, serial, args, table, source)
                if status == b"installed":
                    installed += 1
                elif status != b"present":
                    raise RuntimeError(f"无法确认 {table.name} 安装结果")
    _shell(adb_path, serial, _CHECK_CATALOG, name, catalog_hash)
    return installed


def prepare_game_master_cache(adb_path, serial, *, backup_dir=None):
    """Preflight a cold start. A running game or an uninitialized catalog returns None."""
    if not isinstance(serial, str) or not serial.strip():
        raise ValueError("需要明确指定 adb 设备")
    state = _shell(adb_path, serial, _GAME_PROCESSES + r'''
running=$(game_processes)
if [ -n "$running" ]; then echo skip; exit 0; fi
if [ -e "$1" ] || [ -L "$1" ]; then
    [ "$(realpath "$1")" = "$1" ] && [ -d "$1" ] && [ -x "$1" ] ||
        { echo "master_data 目录无效" >&2; exit 1; }
fi
if [ ! -e "$1/catalogs" ] && [ ! -L "$1/catalogs" ]; then echo skip; exit 0; fi
''' + _CATALOG_DIR + r'''
set -- "$catalog_dir"/*.json
if [ "$#" -eq 1 ] && [ ! -e "$1" ] && [ ! -L "$1" ]; then echo skip; else echo ready; fi
''').strip()
    if state == b"skip":
        return None
    if state != b"ready":
        raise RuntimeError("无法确认主数据缓存状态")
    return restore_game_master_cache(adb_path, serial, backup_dir=backup_dir)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按当前官方 catalog 补全游戏外部 SQLite 缓存")
    parser.add_argument("--adb", required=True, help="adb 可执行文件路径")
    parser.add_argument("--serial", required=True, help="目标 adb 设备序列号")
    parser.add_argument("--backup-dir", help="可选的本地只读备份目录，按清单哈希查找 .db 文件")
    options = parser.parse_args()
    try:
        count = restore_game_master_cache(options.adb, options.serial, backup_dir=options.backup_dir)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"缓存修复失败：{exc}", file=sys.stderr)
        sys.exit(1)
    print(f"缓存校验完成，新增 {count} 个表文件")
