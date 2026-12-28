"""Offline regression tests for the public release workflow."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish as p


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.feed = self.folder / "latest.json"
        self.apk = self.folder / "Nagi-1.4.12.apk"
        self.apk.write_bytes(b"payload")
        self.info = dict(schema=1, packageName=p.PACKAGE, versionName="1.4.12", versionCode=23,
                         minSdk=29, notes=["更新しました。"], bytes=7, sha256=p.sha(self.apk))
        self.feed.write_text(json.dumps(self.info))
        self.previous = dict(self.info, versionName="1.4.11", versionCode=22)
        self.digest = p.sha(self.feed)
        self.repo = dict(full_name=p.REPO, id=p.REPO_ID, visibility="public", default_branch="main")
        self.drafts = []
        self.actions = []

    def api(self, path=""):
        return {"": self.repo, "/releases?per_page=100": self.drafts,
                "/releases/latest": {"tag_name": "v1.4.11"}}[path]

    def gh(self, *args, body=None):
        self.assertEqual(args[0], "release")
        self.assertEqual(args[2], "v1.4.12")
        self.assertEqual(args[args.index("--repo") + 1], p.REPO)
        self.actions.append(args[1])
        if args[1] == "create":
            self.assertIn("--draft", args)
            self.assertEqual(args[args.index("--target") + 1], "main")
            assets = [dict(name=f.name, size=f.stat().st_size, digest="sha256:" + p.sha(f),
                           state="uploaded", content_type=mime) for f, mime in zip(
                               args[-2:], ("application/vnd.android.package-archive", "application/json"))]
            self.drafts.append(dict(tag_name=args[2], draft=True, prerelease=False, target_commitish="main",
                                    name=args[args.index("--title") + 1], body=body.decode(), assets=assets))
        elif args[1] == "download":
            for f in (self.apk, self.feed):
                (Path(args[args.index("--dir") + 1]) / f.name).write_bytes(f.read_bytes())
        elif args[1] == "edit":
            self.assertIn("--draft=false", args)
            self.assertIn("--latest", args)
        else:
            self.fail("Unexpected CLI operation")

    def publish(self):
        responses = [(self.previous, self.digest), (self.info, p.sha(self.feed))]
        with patch.object(p, "gh", self.gh), patch.object(p, "api", self.api), \
                patch.object(p, "current", side_effect=responses) as current, \
                patch.object(p, "verify_apk"), patch("builtins.print"):
            p.publish(self.folder)
        return current

    def test_create_then_resume_identical_draft(self):
        current = self.publish()
        self.assertEqual(self.actions, ["create", "download", "edit"])
        self.assertEqual(current.call_count, 2)
        self.actions.clear()
        self.publish()
        self.assertEqual(self.actions, ["download", "edit"])

    def test_wait_for_new_draft_to_appear(self):
        api = self.api
        def delayed(path=""):
            if path == "/releases?per_page=100" and self.drafts and not delay.called:
                return []
            return api(path)
        with patch.object(p.time, "sleep") as delay, patch.object(self, "api", delayed):
            self.publish()
            delay.assert_called_once_with(1)
        self.assertEqual(self.actions, ["create", "download", "edit"])

    def test_identical_release_is_not_republished(self):
        self.previous = self.info
        self.publish()
        self.feed.write_text(json.dumps(self.info) + "\n")
        with self.assertRaisesRegex(ValueError, "different bytes"):
            self.publish()
        self.assertFalse(self.actions)

    def test_reject_downgrade_or_conflicting_version(self):
        previous = self.previous
        for change in (dict(versionCode=24), dict(versionName="1.4.13"),
                       dict(self.info, notes=["変更"]), dict(versionCode=23)):
            self.previous = dict(previous, **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.publish()
        self.assertFalse(self.actions)

    def test_reject_wrong_repo_or_extra_input(self):
        self.repo["id"] += 1
        with self.assertRaises(ValueError):
            self.publish()
        self.repo["id"] -= 1
        (self.folder / "extra").touch()
        with self.assertRaises(ValueError):
            self.publish()
        self.assertFalse(self.actions)

    def test_reject_damaged_download_or_conflicting_draft(self):
        self.publish()
        self.actions.clear()
        with patch.object(Path, "write_bytes"), self.assertRaises(FileNotFoundError):
            self.publish()
        self.assertEqual(self.actions, ["download"])
        self.actions.clear()
        for change in (dict(digest=None), dict(size=1), dict(content_type="text/html")):
            with patch.dict(self.drafts[0]["assets"][0], change), self.assertRaises(ValueError):
                self.publish()
        for change in (dict(draft=False), dict(body="conflict"), dict(assets=[])):
            with patch.dict(self.drafts[0], change), self.assertRaises(ValueError):
                self.publish()
        self.assertFalse(self.actions)

    def test_reject_malformed_feed(self):
        for change in (dict(versionName="../bad"), dict(sha256="x"), dict(notes=["one\ntwo"]),
                       dict(schema=True), dict(packageName="other"), dict(extra="metadata")):
            self.feed.write_text(json.dumps(dict(self.info, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                p.read_feed(self.feed)
        self.feed.write_text('{"schema":1,' + json.dumps(self.info)[1:])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            p.read_feed(self.feed)

    def test_wait_for_cdn(self):
        expected = (self.info, self.digest)
        replies = [ValueError("Not ready"), (self.previous, self.digest), expected]
        with patch.object(p, "current", side_effect=replies), patch.object(p.time, "sleep") as delay:
            self.assertEqual(p.check_public(expected), expected)
            self.assertEqual(delay.call_count, 2)

    def test_reject_invalid_signer_or_extra_permission(self):
        cert = f"Signer #1 certificate SHA-256 digest: {p.CERT}\n".encode()
        manifest = (f"package: name='{p.PACKAGE}' versionCode='23' versionName='1.4.12' \n"
                    "minSdkVersion:'29'\napplication-label:'凪キーボード'\n").encode()
        with patch.dict(os.environ, JAVA_HOME="/jdk", ANDROID_HOME="/sdk"), \
                patch.object(p.subprocess, "check_output", side_effect=[
                    b"unknown", cert, manifest, b"unexpected permission"
                ]):
            with self.assertRaisesRegex(ValueError, "signer"):
                p.verify_apk(self.apk, self.info)
            with self.assertRaisesRegex(ValueError, "permissions"):
                p.verify_apk(self.apk, self.info)
        self.apk.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "match"):
            p.verify_apk(self.apk, self.info)


if __name__ == "__main__":
    unittest.main()
