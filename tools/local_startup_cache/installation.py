"""Local MuMu 0 identity and the current official package and catalog fingerprints."""
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "agent"))
import GameMasterCache as cache

ADB = Path(r"C:\Program Files\Netease\MuMu\nx_main\adb.exe")
SERIAL = "127.0.0.1:16384"
CATALOG_NAME = "TO6-ZXTwjexET90Ne2IZoEz8Du8PGBtUHv95zkIqk61vozIZh0GP5IDiRgKVJqm9_og5fvVXJH9hSxe7FsBxsw.json"
CATALOG_SHA = "bfdcde3d73da4e08e44739e8a9a1d4af8cccd711f1855ff2dab1e0d67f62ba47"
ACL_SHA = "3bfd992a8e5a776811e96d9fda218cfc97f707794a12e92415a9d0456e75984f"


def check_local_adb():
    overrides = ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_ADB_SERVER_PORT",
                 "ADB_SERVER_PORT", "ANDROID_SERIAL")
    if any(os.environ.get(key) for key in overrides):
        raise ValueError("ADB endpoint overrides are not supported for this installation")
    if ADB.resolve(strict=True) != ADB or not ADB.is_file():
        raise ValueError("Expected the local MuMu installation of adb.exe")

PACKAGE = r'''
pkg=com.bandainamcoent.gget_WW
apkpaths=$(pm path "$pkg") || exit 1
base=; native=; assets=
for line in $apkpaths; do
    case "$line" in
        package:/data/app/*/base.apk) [ -z "$base" ] || exit 1; base=${line#package:} ;;
        package:/data/app/*/split_config.arm64_v8a.apk) [ -z "$native" ] || exit 1; native=${line#package:} ;;
        package:/data/app/*/split_UnityDataAssetPack.apk) [ -z "$assets" ] || exit 1; assets=${line#package:} ;;
        *) echo "Unexpected package split" >&2; exit 1 ;;
    esac
done
[ -f "$base" ] && [ -f "$native" ] && [ -f "$assets" ] || exit 1
[ "${base%/*}" = "${native%/*}" ] && [ "${base%/*}" = "${assets%/*}" ] || exit 1
meta=$(dumpsys package "$pkg")
printf '%s\n' "$meta" | grep -qE 'versionCode=26111700([[:space:]]|$)' || exit 1
printf '%s\n' "$meta" | grep -qE 'versionName=2\.8\.1[[:space:]]*$' || exit 1
uid=$(printf '%s\n' "$meta" | sed -n 's/^[[:space:]]*userId=//p')
[ "$uid" = 10049 ] || { echo "Game UID changed" >&2; exit 1; }
updated=$(printf '%s\n' "$meta" | sed -n 's/^[[:space:]]*lastUpdateTime=//p')
case "$updated" in
    '2026-11-19 17:04:25')
        profile=original
        expected_base=2d29a08ef11cd1f0808f033a028ee11dd80639cd6843767e07ba0d6045c030db
        expected_native=aaedf8b6a8cbad38e7d9ae22752e7f37989a3b065fb804457262beeac4896c3e
        expected_assets=
        ;;
    '2026-11-26 16:06:22')
        installer=$(printf '%s\n' "$meta" | sed -n 's/^[[:space:]]*installerPackageName=//p')
        [ "$installer" = com.android.vending ] ||
            { echo "Unexpected installer for the Play package" >&2; exit 1; }
        profile=play_20261126
        expected_base=f9903fc67ca3f4993360d10ff9e45cfc0befec9f66291305f589325c4a16d385
        expected_native=33ffc088e2ba192db354f339eaeb149c1c80d1c1c5e548d689607490ef5a62d2
        expected_assets=9686a7b0a883c5bbdb2668532d45acd52be455517919d9c21cfc229103117942
        ;;
    *) echo "Package was replaced; revalidate candidates" >&2; exit 1 ;;
esac
'''
APK_BYTES = r'''
[ "$(sha256sum -b "$base")" = "$expected_base" ] &&
[ "$(sha256sum -b "$native")" = "$expected_native" ] &&
{ [ -z "$expected_assets" ] || [ "$(sha256sum -b "$assets")" = "$expected_assets" ]; } ||
    { echo "Installed build differs from audited package" >&2; exit 1; }
'''
