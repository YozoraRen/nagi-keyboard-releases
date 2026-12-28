"""Validate and publish the two files consumed by Nagi Keyboard on Android."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

REPO = "YozoraRen/nagi-keyboard-releases"
REPO_ID = 1512297418
RELEASES = f"https://github.com/{REPO}/releases"
LATEST = RELEASES + "/latest/download/latest.json"
PACKAGE = "jp.nagi.keyboard"
CERT = "573c44ce4afe40a0a2b9dc090bab7cb72f8eb573e6f8497d1f8e9ee82e18d454"
MAX_JSON = 16 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_feed(path):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "Duplicate JSON keys")
        return dict(pairs)

    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= MAX_JSON,
            "Invalid latest.json file")
    info = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique)
    require(isinstance(info, dict) and info.keys() == {
        "schema", "packageName", "versionName", "versionCode", "minSdk", "bytes", "sha256", "notes"
    }, "Invalid update schema")
    for key, limit in (("schema", 1), ("versionCode", 2_100_000_000), ("minSdk", 999),
                       ("bytes", 192 * 1024 * 1024)):
        require(type(info[key]) is int and 1 <= info[key] <= limit, f"Invalid {key}")
    component = r"(?:0|[1-9][0-9]{0,5})"
    require(info["packageName"] == PACKAGE and isinstance(info["versionName"], str)
            and re.fullmatch(rf"{component}(?:\.{component}){{2}}", info["versionName"])
            and isinstance(info["sha256"], str) and re.fullmatch("[a-f0-9]{64}", info["sha256"]),
            "Invalid package, version or APK hash")
    notes = info["notes"]
    require(isinstance(notes, list) and 1 <= len(notes) <= 5 and all(
        isinstance(note, str) and note.strip() and len(note.encode("utf-16le")) <= 300
        and not re.search(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", note)
        for note in notes), "Invalid release notes")
    return info


def filename(info):
    return f"Nagi-{info['versionName']}.apk"


def verify_apk(path, info):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size == info["bytes"]
            and sha(path) == info["sha256"], "APK does not match latest.json")
    tools = Path(os.environ["ANDROID_HOME"]) / "build-tools/36.0.0"

    def inspect(tool, *args):
        env = {k: os.environ[k] for k in ("PATH", "JAVA_HOME", "HOME")}
        return subprocess.check_output([tools / tool, *args, path], env=env,
                                       timeout=90, stderr=subprocess.DEVNULL).decode().splitlines()

    certs = inspect("apksigner", "verify", "--print-certs")
    require([line for line in certs if re.match(r"Signer #\d+ certificate SHA-256 digest:", line)]
            == ["Signer #1 certificate SHA-256 digest: " + CERT], "Invalid APK signer")
    manifest = inspect("aapt2", "dump", "badging")
    expected = f"package: name='{PACKAGE}' versionCode='{info['versionCode']}' versionName='{info['versionName']}' "
    require(manifest and manifest[0].startswith(expected) and "application-debuggable" not in manifest
            and "application-label:'凪キーボード'" in manifest and f"minSdkVersion:'{info['minSdk']}'" in manifest,
            "Invalid Android manifest")
    require(sorted(inspect("aapt2", "dump", "permissions")) == sorted([
        "package: " + PACKAGE, "uses-permission: name='android.permission.INTERNET'",
        "uses-permission: name='android.permission.REQUEST_INSTALL_PACKAGES'"]), "Unexpected permissions")
    with zipfile.ZipFile(path) as archive:
        for asset in ("lexicon.kana", "usage.kana", "supplement.kana", "notices.txt"):
            require(archive.getinfo("assets/" + asset).file_size > 0, "Missing keyboard data")
        require(any(LATEST.encode() in archive.read(n) for n in archive.namelist()
                    if re.fullmatch(r"classes\d*\.dex", n)), "Incorrect update URL")


def gh(*args, body=None):
    return subprocess.check_output(["gh", *args], input=body, timeout=300)


def api(path=""):
    return json.loads(gh("api", f"repos/{REPO}{path}"))


def download(url, dest, limit):
    # Follow the same HTTPS path as the Android client, without a GitHub login.
    result = subprocess.check_output([
        "/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
        "--max-redirs", "2", "--connect-timeout", "15", "--max-time", "180",
        "--max-filesize", str(limit), "-H", "Cache-Control: no-cache", "-H", "Accept-Encoding: identity",
        "-w", "%{http_code} %{url_effective}", "-o", dest, url
    ], env={"PATH": "/usr/bin:/bin"}, timeout=200).decode()
    require(result.startswith(f"200 https://release-assets.githubusercontent.com/github-production-release-asset/{REPO_ID}/")
            and 0 < dest.stat().st_size <= limit, "Unexpected public download destination")


def verify_files(record, paths):
    assets = record["assets"]
    require(len(assets) == 2 and {a["name"] for a in assets} == set(paths), "Unexpected release assets")
    for asset in assets:
        name = asset["name"]
        types = ("application/json",) if name == "latest.json" else (
            "application/vnd.android.package-archive", "application/octet-stream")
        path = paths[name]
        require(asset["state"] == "uploaded" and asset["content_type"] in types
                and asset["size"] == path.stat().st_size and asset["digest"] == "sha256:" + sha(path),
                "Unexpected release asset attributes")


def current():
    record = api("/releases/latest")
    with tempfile.TemporaryDirectory() as tmp:
        feed = Path(tmp) / "latest.json"
        download(LATEST + "?check=" + str(time.time_ns()), feed, MAX_JSON)
        info = read_feed(feed)
        tag = "v" + info["versionName"]
        require(not record["draft"] and not record["prerelease"] and record["tag_name"] == tag,
                "Public update feed and release disagree")
        apk = Path(tmp) / filename(info)
        download(f"{RELEASES}/download/{tag}/{apk.name}", apk, info["bytes"])
        verify_files(record, {apk.name: apk, feed.name: feed})
        verify_apk(apk, info)
        return info, sha(feed)


def check_public(expected=None):
    for attempt in range(6):
        try:
            info, digest = current()
            require(expected is None or expected == (info, digest), "Public update feed is out of date")
            return info, digest
        except (ValueError, subprocess.CalledProcessError):
            if attempt == 5:
                raise
            time.sleep(2 ** attempt)


def publish(folder):
    repo = api()
    require(repo["id"] == REPO_ID and repo["full_name"] == REPO and repo["visibility"] == "public"
            and repo["default_branch"] == "main", "Unexpected destination")
    feed = folder / "latest.json"
    info = read_feed(feed)
    apk = folder / filename(info)
    require(not folder.is_symlink() and set(folder.iterdir()) == {feed, apk}, "Unexpected input files")
    verify_apk(apk, info)
    previous, previous_digest = check_public()
    version = info["versionName"]
    tag = "v" + version
    if previous == info:
        require(sha(feed) == previous_digest, "Published update feed has different bytes")
        print("公開済みの APK と更新情報が一致しました。", RELEASES + "/tag/" + tag)
        return
    require(info["versionCode"] > previous["versionCode"] and
            tuple(map(int, version.split("."))) > tuple(map(int, previous["versionName"].split("."))),
            "Both version numbers must increase")

    def drafts():
        return [r for r in api("/releases?per_page=100") if r["tag_name"] == tag]

    title = "凪キーボード " + version
    changes = "\n".join("- " + note for note in info["notes"])
    notes = (f"[{title} をダウンロード]({RELEASES}/download/{tag}/{apk.name})\n\n"
             "1.4.3 以降は設定の「アプリの更新」から更新できます。"
             f"初回や旧版からの移行は[利用案内](https://github.com/{REPO}#readme)をご確認ください。\n\n"
             f"## 変更点\n\n{changes}\n\nAPK の SHA-256 は `{info['sha256']}` です。")
    records = drafts()
    if not records:
        gh("release", "create", tag, "--repo", REPO, "--target", "main", "--draft",
           "--title", title, "--notes-file", "-", apk, feed, body=notes.encode())
        # The release listing and its asset digests may lag behind the upload.
        for delay in (0, 1, 2, 4, 8):
            if delay:
                time.sleep(delay)
            records = drafts()
            if (len(records) == 1 and len(records[0]["assets"]) == 2
                    and all(a.get("digest") for a in records[0]["assets"])):
                break
    require(len(records) == 1, "Missing or ambiguous draft")
    draft = records[0]
    require(draft["draft"] and not draft["prerelease"] and draft["target_commitish"] == "main"
            and draft["name"] == title and draft["body"].splitlines() == notes.splitlines(),
            "Refusing to replace an existing release or a conflicting draft")
    paths = {apk.name: apk, feed.name: feed}
    verify_files(draft, paths)
    with tempfile.TemporaryDirectory() as tmp:
        gh("release", "download", tag, "--repo", REPO, "--dir", tmp,
           "--pattern", apk.name, "--pattern", feed.name)
        for name, original in paths.items():
            require(sha(Path(tmp) / name) == sha(original), "Draft download mismatch")
    require(api("/releases/latest")["tag_name"] == "v" + previous["versionName"],
            "Latest changed while preparing the release")
    gh("release", "edit", tag, "--repo", REPO, "--draft=false", "--latest")
    check_public((info, sha(feed)))
    print("公開 APK と更新情報を照合しました。", RELEASES + "/tag/" + tag)


if __name__ == "__main__":
    if len(sys.argv) != 2 or os.environ.get("GITHUB_REPOSITORY") != REPO or not os.environ.get("GH_TOKEN"):
        sys.exit("Run from the release workflow with one input directory.")
    publish(Path(sys.argv[1]).absolute())
