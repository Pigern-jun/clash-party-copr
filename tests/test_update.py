import os
import stat
import unittest
from unittest.mock import patch

import update


VERSION = "2.0.6"
NAME = f"clash-party-linux-{VERSION}-x86_64.rpm"
ASSET = {
    "name": NAME,
    "browser_download_url": f"{update.GITHUB}/releases/download/v{VERSION}/{NAME}",
    "state": "uploaded",
    "size": 1000,
    "digest": "sha256:" + "a" * 64,
}


def release(**kwargs):
    data = {"tag_name": "v" + VERSION, "draft": False, "prerelease": False,
            "assets": [dict(ASSET)]}
    data.update(kwargs)
    return data


def build(state, version="2.0.6-1.fc44", bid=123):
    return {"state": state, "id": bid,
            "source_package": {"name": "clash-party", "version": version}}


class FakeRPM:
    def __init__(self, tags=None, arrays=None):
        self.tags = tags or {}
        self.arrays = arrays or {}

    def tag(self, name):
        return self.tags.get(name, "")

    def array(self, *tags):
        return self.arrays.get(tags, [])


class UpdateTests(unittest.TestCase):
    def test_release_plan(self):
        with patch.dict(os.environ, {"PACKAGING_RELEASE": "1"}):
            plan = update.release_plan(release())
        self.assertEqual(plan["version"], VERSION)
        self.assertEqual(plan["sha256"], "a" * 64)
        self.assertEqual(plan["asset_name"], NAME)

    def test_reject_prerelease_and_missing_asset(self):
        for data in (release(prerelease=True), release(assets=[]),
                     release(tag_name="v2.0.6-beta")):
            with self.subTest(data=data), self.assertRaises(RuntimeError):
                update.release_plan(data)

    def test_reject_missing_digest_and_unexpected_url(self):
        for override in ({"digest": None}, {"browser_download_url": "https://example.org/x"}):
            with self.subTest(override=override), self.assertRaises(RuntimeError):
                update.release_plan(release(assets=[{**ASSET, **override}]))

    def test_version_decision(self):
        target = (2, 0, 6, 1)
        self.assertTrue(update.decision([], target)[0])
        self.assertTrue(update.decision([build("succeeded", "2.0.5-1.fc44")], target)[0])
        self.assertFalse(update.decision([build("succeeded")], target)[0])
        self.assertFalse(update.decision([build("succeeded", "2.1.0-1.fc44")], target)[0])
        self.assertFalse(update.decision([build("running")], target)[0])
        self.assertTrue(update.decision([build("failed")], target)[0])
        self.assertTrue(update.decision([build("succeeded")], (2, 0, 6, 2))[0])

    def test_retry_limit(self):
        builds = [build("failed", bid=i) for i in range(3)]
        with self.assertRaises(RuntimeError):
            update.decision(builds, (2, 0, 6, 1))
        self.assertTrue(update.decision(builds, (2, 0, 6, 1), retry_failed=True)[0])

    def test_corrupt_build_version(self):
        with self.assertRaises(RuntimeError):
            update.decision([build("succeeded", "bad")], (2, 0, 6, 1))

    def test_metadata_manifest(self):
        arrays = {
            ("FILENAMES", "FILEMODES", "FILEUSERNAME", "FILEGROUPNAME", "FILEFLAGS", "FILELINKTOS"): [
                ["/opt/Clash Party", str(stat.S_IFDIR | 0o755), "root", "root", "0", ""],
                ["/opt/Clash Party/app", str(stat.S_IFREG | 0o755), "root", "root", "0", ""],
                ["/opt/Clash Party/LICENSE", str(stat.S_IFREG | 0o644), "root", "root", "128", ""],
                ["/etc/clash-party.conf", str(stat.S_IFREG | 0o644), "root", "root", "17", ""],
            ],
            ("FILECAPS",): [[""], ["cap_net_bind_service=ep"], [""], [""]],
        }
        manifest = update.files_spec(update.file_metadata(FakeRPM(arrays=arrays)))
        self.assertIn('%attr(0755,root,root) %dir "/opt/Clash Party"', manifest)
        self.assertIn('%caps(cap_net_bind_service=ep) "/opt/Clash Party/app"', manifest)
        self.assertIn('%license "/opt/Clash Party/LICENSE"', manifest)
        self.assertIn('%config(noreplace) "/etc/clash-party.conf"', manifest)

    def test_reject_unsupported_path_and_symlink_parent(self):
        tag = ("FILENAMES", "FILEMODES", "FILEUSERNAME", "FILEGROUPNAME", "FILEFLAGS", "FILELINKTOS")
        regular = str(stat.S_IFREG | 0o644)
        for rows in (
            [["/home/user/x", regular, "root", "root", "0", ""]],
            [["/opt/test", str(stat.S_IFLNK | 0o777), "root", "root", "0", "/etc"],
             ["/opt/test/child", regular, "root", "root", "0", ""]],
        ):
            with self.subTest(rows=rows), self.assertRaises(RuntimeError):
                update.file_metadata(FakeRPM(arrays={tag: rows}))

    def test_scriptlets_escaped(self):
        fixture = FakeRPM(tags={"POSTIN": "printf '%s\\n' a\n"},
                          arrays={("POSTINPROG",): [["/bin/sh"]]})
        self.assertEqual(update.scriptlet_spec(update.scriptlets(fixture)),
                         "%post -p /bin/sh\nprintf '%%s\\n' a")

    def test_reject_trigger(self):
        with self.assertRaises(RuntimeError):
            update.scriptlets(FakeRPM(arrays={("TRIGGERSCRIPTS",): [["echo trigger"]]}))

    def test_dependencies(self):
        tags = ("REQUIRENAME", "REQUIREFLAGS:depflags", "REQUIREVERSION", "REQUIREFLAGS")
        fixture = FakeRPM(arrays={
            tags: [["rpmlib(PayloadIsZstd)", "<=", "5.4.18-1", "10"],
                   ["wl-clipboard", "", "", "0"],
                   ["systemd", ">=", "250", str((1 << 10) | 12)]],
            ("PROVIDENAME", "PROVIDEFLAGS:depflags", "PROVIDEVERSION", "PROVIDEFLAGS"):
                [["clash-party", "=", "2.0.6-1", "8"]],
        })
        self.assertEqual(update.dependencies(fixture),
                         ["Requires(post): systemd >= 250", "Requires: wl-clipboard"])

    def test_template(self):
        self.assertEqual(update.render_spec("Version: @VERSION@", {"VERSION": "2.0.6"}), "Version: 2.0.6")
        with self.assertRaises(RuntimeError):
            update.render_spec("@UNKNOWN@", {})


if __name__ == "__main__":
    unittest.main()
