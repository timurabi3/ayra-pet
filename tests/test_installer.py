"""Install only into a disposable directory. Downloads and mounts are fixtures."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "darwin", "uses macOS plist and JSON readers")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "fixture-bin"
        self.bin.mkdir()
        self.target = self.root / "Test Apps" / "Ayra Pet.app"
        self.source = self.root / "payload" / self.target.name
        self.bundle(self.target, "old")
        self.bundle(self.source, "new")
        image = b"fixture image"
        (self.root / "image").write_bytes(image)
        (self.root / "latest").write_text(json.dumps({
            "tag_name": "v1.3.0",
            "assets": [{"name": "AyraPet-v1.3.0-macOS.dmg", "size": len(image),
                        "digest": "sha256:" + hashlib.sha256(image).hexdigest()}],
        }))
        self.stub("curl", """
            case "$*" in *releases/latest*download*) src=image;;
                *api.github.com*) src=latest;; *) src=image;; esac
            budget=0 connect=0 speed=0 window=0
            while [ "$1" != -o ]; do
                case "$1" in
                    --max-time) budget="$2"; shift ;;
                    --connect-timeout) connect="$2"; shift ;;
                    --speed-limit) speed="$2"; shift ;;
                    --speed-time) window="$2"; shift ;;
                esac
                shift
            done
            if [ "$FAIL" = slow ]; then
                if [ "$src" = image ]; then
                    (( budget >= 600 && budget <= 3600 && connect > 0 && connect <= 30 )) || exit 28
                    (( speed >= 1 && speed <= 1024 && window >= 30 && window <= 90 )) || exit 28
                else
                    (( budget > 0 && budget <= 60 )) || exit 28
                fi
            elif [ "$FAIL" = stalled ] && [ "$src" = image ]; then
                printf 'partial' > "$2"
                exit 28
            fi
            cp "$FIXTURES/$src" "$2"
        """)
        self.stub("hdiutil", """
            case "$1" in
                verify) [ "$FAIL" != image ];;
                attach)
                    while [ "$1" != -mountpoint ]; do shift; done
                    cp -R "$FIXTURES/payload/." "$2/"
                    ;;
                detach) exit 0;;
                *) exit 2;;
            esac
        """)
        self.stub("ditto", """
            mkdir -p "$2"
            [ "$FAIL" != copy ] || exit 1
            cp -R "$1/." "$2/"
            if [ "$FAIL" = switched ]; then
                /bin/mv "$INSTALL_DIR/Ayra Pet.app" "$FIXTURES/original.app"
                mkdir "$INSTALL_DIR/Ayra Pet.app"
                touch "$INSTALL_DIR/Ayra Pet.app/foreign"
            fi
        """)
        self.stub("codesign", '[ "$FAIL" != signature ]')
        self.stub("mv", """
            /bin/mv "$@"
            case "$2" in
                */previous.app)
                    if [ "$FAIL" = rename ]; then
                        /bin/mv "${2%/*}/Ayra Pet.app" "$FIXTURES/lost-stage"
                    elif [ "$FAIL" = collision ]; then
                        mkdir "$INSTALL_DIR/Ayra Pet.app"
                        touch "$INSTALL_DIR/Ayra Pet.app/foreign"
                    fi
                    ;;
            esac
        """)
        self.stub("open", 'touch "$FIXTURES/opened"')

    @staticmethod
    def bundle(path, marker, identifier="xyz.ayrapet.app"):
        executable = path / "Contents" / "MacOS" / "Ayra Pet"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text(marker)
        executable.chmod(0o755)
        (path / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": identifier, "CFBundleExecutable": "Ayra Pet",
            "CFBundleShortVersionString": "1.3.0",
        }))

    def stub(self, name, body):
        file = self.bin / name
        file.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
        file.chmod(0o755)

    def install(self, fail=""):
        env = dict(PATH=f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
                   INSTALL_DIR=str(self.target.parent), HOME=str(self.root),
                   TMPDIR=str(self.root), FIXTURES=str(self.root), NO_OPEN="1", FAIL=fail)
        result = subprocess.run(["/bin/bash", str(Path(__file__).parents[1] / "install.sh")],
                                env=env, capture_output=True, timeout=30, text=True)
        self.assertFalse((self.root / "opened").exists())
        return result

    def assert_original(self, fail=""):
        self.assertNotEqual(self.install(fail).returncode, 0)
        self.assertEqual((self.target / "Contents/MacOS/Ayra Pet").read_text(), "old")

    def test_upgrades_only_the_expected_bundle_without_launch(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / "Contents/MacOS/Ayra Pet").read_text(), "new")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_slow_image_has_time_to_finish_but_metadata_is_bounded(self):
        result = self.install("slow")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / "Contents/MacOS/Ayra Pet").read_text(), "new")

    def test_stalled_download_preserves_app_and_releases_lock(self):
        self.assert_original("stalled")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])
        self.assertEqual(self.install().returncode, 0)

    def test_failed_copy_and_commit_preserve_installed_app(self):
        for error in ("copy", "rename"):
            with self.subTest(error=error):
                self.assert_original(error)

    def test_integrity_errors_leave_installed_app_intact(self):
        for error in ("image", "signature"):
            with self.subTest(error=error):
                self.assert_original(error)
        (self.root / "image").write_bytes(b"fixture IMAGE")
        self.assert_original()

    def test_foreign_bundle_and_non_app_destination_are_preserved(self):
        self.bundle(self.source, "new", "org.example.other")
        self.assert_original()
        self.bundle(self.source, "new")
        self.bundle(self.target, "old", "org.example.unrelated")
        self.assert_original()

    def test_existing_symlink_is_not_replaced(self):
        real = self.root / "private.app"
        self.target.rename(real)
        self.target.symlink_to(real)
        self.assert_original()
        self.assertTrue(self.target.is_symlink())

    def test_concurrent_install_preserves_lock_and_current_app(self):
        lock = self.target.parent / ".ayra-pet-install.lock"
        lock.mkdir()
        self.assert_original()
        self.assertTrue(lock.is_dir())

    def test_replacement_during_staging_is_not_removed(self):
        result = self.install("switched")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.target / "foreign").exists())
        self.assertEqual((self.root / "original.app/Contents/MacOS/Ayra Pet").read_text(), "old")

    def test_destination_created_after_backup_preserves_both_items(self):
        result = self.install("collision")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.target / "foreign").exists())
        self.assertFalse((self.target / self.target.name).exists())
        backups = list(self.target.parent.glob(".ayra-pet-install.*/previous.app"))
        self.assertEqual(len(backups), 1)
        self.assertIn(str(backups[0]), result.stderr)
        self.assertEqual((backups[0] / "Contents/MacOS/Ayra Pet").read_text(), "old")

    def test_newer_or_unreadable_installed_version_is_preserved(self):
        for version in ("1.3.1", "1.10.0", "2.0.0", "unexpected", "1.3.0-beta", ""):
            with self.subTest(version=version):
                self.set_installed_version(version)
                self.assert_original()

    def test_same_version_repair_and_older_versions_can_install(self):
        for version in ("1.3.0", "1.2.19", "0.12.0"):
            with self.subTest(version=version):
                self.set_installed_version(version)
                self.assertEqual(self.install().returncode, 0)
                self.assertEqual((self.target / "Contents/MacOS/Ayra Pet").read_text(), "new")

    def set_installed_version(self, version):
        info = self.target / "Contents" / "Info.plist"
        plist = plistlib.loads(info.read_bytes())
        plist["CFBundleShortVersionString"] = version
        info.write_bytes(plistlib.dumps(plist))

    def test_wrong_version_rejected(self):
        info = self.source / "Contents" / "Info.plist"
        plist = plistlib.loads(info.read_bytes())
        plist["CFBundleShortVersionString"] = "0.1.0"
        info.write_bytes(plistlib.dumps(plist))
        self.assert_original()

    def test_no_digest_is_not_a_release(self):
        (self.root / "latest").write_text('{"tag_name":"v1.3.0","assets":[]}')
        self.assert_original()


if __name__ == "__main__":
    unittest.main()
