"""No Android connection. Replay the device filesystem operations on a temporary NTFS directory."""
import hashlib
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "local_startup_cache"))
import restore
import installation


class LocalShell:
    def __init__(self, root):
        self.root = root
        self.path = "/" + root.drive[0].lower() + root.as_posix()[2:]
        self.after_push = None

    def liveguard(self, **_):
        return '[ -f "$1/compatible" ] || exit 1\n'

    def shell(self, script, *args):
        # Android toybox prints only the digest for -b; GNU coreutils also prints the filename.
        script = 'set -eu\nsha256sum() { command sha256sum "$2" | cut -c1-64; }\n' + script
        call = subprocess.run([r"C:\Program Files\Git\bin\bash.exe", "-c", script, "mga",
                               self.path, *args], capture_output=True, text=True, check=True)
        return call.stdout.strip()

    def push(self, source, remote):
        rel = remote.removeprefix(restore.cache.MASTER_DIR + "/")
        shutil.copyfile(source, self.root / rel)
        if self.after_push:
            self.after_push()


@unittest.skipUnless(os.name == "nt" and Path(r"C:\Program Files\Git\bin\bash.exe").is_file(),
                     "local Windows shell harness")
class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "device"
        self.source = Path(temporary.name) / "archive"
        rel = "tables/m_test/" + "A" * 52 + ".bytes"
        self.file = self.root / rel
        self.file.parent.mkdir(parents=True)
        self.marker = self.root / "compatible"
        self.marker.touch()
        src = self.source / rel
        src.parent.mkdir(parents=True)
        src.write_bytes(b"official")
        self.asset = restore.Asset(rel, 8, hashlib.sha256(b"official").hexdigest(), "sample.dat")
        self.shell = LocalShell(self.root)

    def install(self):
        return restore.install_asset(self.shell, self.source, self.asset)

    def assert_clean(self):
        self.assertEqual([], list(self.file.parent.glob(".mga-asset-*")))

    def test_missing_and_verified_existing(self):
        self.assertEqual([self.asset], restore.scan_assets(self.shell, [self.asset]))
        self.assertEqual("installed", self.install())
        self.assertEqual(b"official", self.file.read_bytes())
        self.assertEqual([], restore.scan_assets(self.shell, [self.asset]))
        self.assert_clean()

    def test_existing_difference_prevents_plan_and_publication(self):
        self.file.write_bytes(b"original")
        with self.assertRaises(subprocess.CalledProcessError):
            restore.scan_assets(self.shell, [self.asset])
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertEqual(b"original", self.file.read_bytes())
        self.assert_clean()

    def test_race_with_equivalent_and_conflicting_bytes(self):
        self.shell.after_push = lambda: self.file.write_bytes(b"official")
        self.assertEqual("present", self.install())
        self.file.unlink()
        self.shell.after_push = lambda: self.file.write_bytes(b"fromgame")
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertEqual(b"fromgame", self.file.read_bytes())
        self.assert_clean()

    def test_changed_identity_after_push_cancels_publication(self):
        self.shell.after_push = self.marker.unlink
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertFalse(self.file.exists())
        self.assert_clean()

    def test_missing_parent_is_never_created(self):
        self.file.parent.rmdir()
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            restore.scan_assets(self.shell, [self.asset])
        self.assertIn("Missing required game-created directory: tables/m_test", failed.exception.stderr)
        self.assertFalse(self.file.parent.exists())

    def test_unused_optional_directory_is_reported_and_other_assets_still_scanned(self):
        self.file.parent.rmdir()
        prebuilt = restore.Asset("sqlite_tables/m_test/example.db", 8, self.asset.sha, "example.db")
        (self.root / prebuilt.rel).parent.mkdir(parents=True)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual([prebuilt], restore.scan_assets(self.shell, [self.asset, prebuilt]))
        self.assertIn("game has not created directory tables/m_test", output.getvalue())
        self.assertFalse(self.file.parent.exists())
        self.file.parent.write_bytes(b"unexpected regular file")
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            restore.scan_assets(self.shell, [self.asset, prebuilt])
        self.assertIn("Unsafe table directory: tables/m_test", failed.exception.stderr)

    def test_source_tamper_refused(self):
        (self.source / self.asset.rel).write_bytes(b"tampered")
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertFalse(self.file.exists())
        self.assert_clean()


class ScopeTests(unittest.TestCase):
    def test_missing_language_catalog_requires_independent_evidence(self):
        name = restore.language.LANG_CATALOG
        for plan in (["language_catalogs"], ["language_catalogs/" + name]):
            with self.assertRaisesRegex(ValueError, "Obtain it again"):
                restore.check_language_evidence(plan, None)
            with self.assertRaisesRegex(ValueError, "separate"):
                restore.check_language_evidence(plan, restore.DATA / "language_catalogs" / name)
            with tempfile.TemporaryDirectory() as folder:
                catalog = Path(folder) / name
                catalog.write_bytes(b"changed current catalog")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    restore.check_language_evidence(plan, catalog)
        restore.check_language_evidence(["language_tables"], None)

    def test_optional_inputs_are_omitted_from_healthy_profile(self):
        assets = [restore.Asset(p, 1, "x", "x") for p in
                  ("tables/m_a/key.bytes", "tables/m_b/key.bytes", "sqlite_tables/m_a/key.db")]
        self.assertEqual(assets[1:], restore.startup_assets(assets, False))
        self.assertEqual(assets, restore.startup_assets(assets, True))

    def test_wrong_master_catalog_fails_before_use(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "catalogs" / restore.CATALOG_NAME
            p.parent.mkdir()
            p.write_bytes(b'{"tables":[]}')
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                restore.inventory(Path(temp))

    def test_remote_adb_override_refused(self):
        with patch.dict(os.environ, {"ADB_SERVER_SOCKET": "tcp:192.0.2.1:5037"}):
            with self.assertRaisesRegex(ValueError, "overrides"):
                restore.check_local_adb()

    def test_preexisting_archive_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data"
            target.mkdir()
            existing = target / "old"
            existing.write_bytes(b"old")
            with self.assertRaises(FileExistsError):
                restore.capture(target, None, target, target)
            self.assertEqual(b"old", existing.read_bytes())

    def test_missing_language_parent_planned_once(self):
        module = restore.language
        adapter = module.Restore.__new__(module.Restore)
        adapter.entries = [module.Entry("language_tables"), module.Entry("language_tables/m_test"),
                           module.Entry("language_tables/m_test/file.json", b"ok"),
                           module.Entry("language_catalogs"), module.Entry("language_catalogs/c.json", b"ok")]
        states = {e.path: "M" for e in adapter.entries}
        self.assertEqual(list(module.ROOTS), adapter.plan(states))
        states["language_tables"] = states["language_catalogs"] = "P"
        self.assertEqual(["language_tables/m_test", "language_catalogs/c.json"], adapter.plan(states))


@unittest.skipUnless(os.name == "nt" and Path(r"C:\Program Files\Git\bin\bash.exe").is_file(),
                     "local Windows shell harness")
class InstallationIdentityTests(unittest.TestCase):
    original = ("2026-11-19 17:04:25",
                "2d29a08ef11cd1f0808f033a028ee11dd80639cd6843767e07ba0d6045c030db",
                "aaedf8b6a8cbad38e7d9ae22752e7f37989a3b065fb804457262beeac4896c3e",
                "", "original")
    play = ("2026-11-26 16:06:22",
            "f9903fc67ca3f4993360d10ff9e45cfc0befec9f66291305f589325c4a16d385",
            "33ffc088e2ba192db354f339eaeb149c1c80d1c1c5e548d689607490ef5a62d2",
            "9686a7b0a883c5bbdb2668532d45acd52be455517919d9c21cfc229103117942", "play_20261126")

    def check(self, updated, base, native, assets, profile, installer="com.android.vending", uid="10049", ok=True):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shell = LocalShell(root)
            pkg = root / "installed"
            pkg.mkdir()
            for fname in ("base.apk", "split_config.arm64_v8a.apk", "split_UnityDataAssetPack.apk"):
                (pkg / fname).touch()
            fixture = r'''
pkgdir="$1/installed"
pm() {
    for item in "$pkgdir"/*; do printf 'package:%s\n' "$item"; done
}
dumpsys() {
    printf 'userId=%s\nversionCode=26111700 minSdk=26\nversionName=2.8.1\nlastUpdateTime=%s\ninstallerPackageName=%s\n' "$test_uid" "$updated" "$installer"
}
sha256sum() {
    case "$2" in */base.apk) echo "$base_sha" ;; */split_config.arm64_v8a.apk) echo "$native_sha" ;;
        */split_UnityDataAssetPack.apk) echo "$pack_sha" ;; *) exit 1 ;; esac
}
updated="$2"; base_sha="$3"; native_sha="$4"; pack_sha="$5"; installer="$6"; test_uid="$7"
'''
            # Only remap pm's Android installation root to the empty local fixture.
            identity = installation.PACKAGE.replace("/data/app/", shell.path + "/")
            script = fixture + identity + installation.APK_BYTES + 'printf "%s" "$profile"'
            if ok:
                self.assertEqual(profile, shell.shell(script, updated, base, native, assets, installer, uid))
            else:
                with self.assertRaises(subprocess.CalledProcessError):
                    shell.shell(script, updated, base, native, assets, installer, uid)

    def test_original_and_play_installations_are_accepted(self):
        self.check(*self.original)
        self.check(*self.play)

    def test_third_install_and_mixed_package_components_are_refused(self):
        self.check("2026-11-26 16:06:23", *self.play[1:], ok=False)
        self.check(self.play[0], self.original[1], *self.play[2:], ok=False)
        self.check(self.original[0], self.original[1], self.play[2], *self.original[3:], ok=False)
        self.check(*self.play[:3], "0" * 64, self.play[4], ok=False)
        self.check(*self.play, installer="another.store", ok=False)
        self.check(*self.play, uid="10050", ok=False)


if __name__ == "__main__":
    unittest.main()
