"""Offline tests for the download link updater."""
import base64
import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path]):
    import update_guide as guide


def link(version, mb):
    return (f"**[凪キーボード {version} をダウンロード（APK、{mb} MB）]"
            f"({guide.URL}/v{version}/Nagi-{version}.apk)**")


def blob(text, sha):
    return dict(type="file", encoding="base64", sha=sha,
                content=base64.b64encode(text.encode()).decode())


class GuideTest(unittest.TestCase):
    def setUp(self):
        self.feed = json.dumps(dict(versionName="1.4.12", bytes=64_866_111, sha256="a"*64,
                                    packageName="jp.nagi.keyboard")).encode()
        self.repo = dict(id=1512297418, full_name=guide.REPO, visibility="public", default_branch="main")
        self.latest = dict(tag_name="v1.4.12", draft=False, prerelease=False, assets=[
            dict(name="Nagi-1.4.12.apk", state="uploaded", size=64_866_111, digest="sha256:"+"a"*64),
            dict(name="latest.json", state="uploaded", size=len(self.feed),
                 digest="sha256:"+hashlib.sha256(self.feed).hexdigest())])
        self.original = "# 凪\n\n" + link("1.4.11", "64.8") + "　[更新](url)\n\n" + link("1.4.11", "64.8")
        self.updated = self.original.replace(link("1.4.11", "64.8"), link("1.4.12", "64.9"), 1)
        self.before = blob(self.original, "before")
        self.after = blob(self.updated, "after")
        self.writes = []
        mock = patch.object(guide, "api", side_effect=self.request)
        mock.start()
        self.addCleanup(mock.stop)
        pause = patch.object(guide.time, "sleep")
        pause.start()
        self.addCleanup(pause.stop)

    def request(self, path, body=None):
        if body is not None:
            self.assertEqual(path, "/contents/README.md")
            self.writes.append(body)
            return {"content": {"sha": "after"}}
        return {"": self.repo, "/contents/README.md?ref=main": self.after if self.writes else self.before,
                "/releases/latest": self.latest}[path]

    def test_updates_only_first_link_and_guards_sha(self):
        guide.update(self.feed)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0]["branch"], "main")
        self.assertEqual(self.writes[0]["sha"], "before")
        self.assertEqual(self.writes[0]["content"], self.after["content"])

    def test_idempotent(self):
        self.before = self.after
        guide.update(self.feed)
        self.assertFalse(self.writes)

    def test_refuses_wrong_repo_stale_release_and_changed_files(self):
        for item, prop, value in [(self.repo, "id", 1), (self.repo, "visibility", "private"),
                                  (self.repo, "default_branch", "other"), (self.latest, "tag_name", "v1.4.13"),
                                  (self.latest, "draft", True), (self.latest["assets"][0], "digest", "other"),
                                  (self.latest["assets"][1], "digest", "other")]:
            with self.subTest(prop=prop), patch.dict(item, {prop: value}), self.assertRaises(ValueError):
                guide.update(self.feed)
        self.assertFalse(self.writes)

    def test_refuses_unexpected_template_or_downgrade(self):
        for text in (self.original.replace("64.8", "unknown", 1), self.original.replace("1.4.11", "1.4.20")):
            self.before = blob(text, "before")
            with self.assertRaises(ValueError):
                guide.update(self.feed)
        self.assertFalse(self.writes)

    def test_rechecks_saved_contents(self):
        self.after = self.before
        with self.assertRaises(ValueError):
            guide.update(self.feed)
        self.assertEqual(len(self.writes), 1)


if __name__ == "__main__":
    unittest.main()
