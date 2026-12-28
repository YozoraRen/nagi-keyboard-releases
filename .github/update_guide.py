"""Refresh only the first download link on the distribution repository's main branch."""
import base64
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = "YozoraRen/nagi-keyboard-releases"
URL = f"https://github.com/{REPO}/releases/download"
VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
LINK = re.compile(
    rf"\*\*\[凪キーボード ({VERSION}) をダウンロード（APK、\d+\.\d MB）\]"
    rf"\({re.escape(URL)}/v\1/Nagi-\1\.apk\)\*\*"
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def api(path, body=None):
    args = ["gh", "api", "--hostname", "github.com", f"repos/{REPO}{path}"]
    if body is not None:
        args.extend(["--method", "PUT", "--input", "-"])
    return json.loads(subprocess.check_output(args, input=json.dumps(body).encode() if body else None,
                                              timeout=60))


def read_guide():
    item = api("/contents/README.md?ref=main")
    require(item["type"] == "file" and item["encoding"] == "base64", "Unexpected guide format")
    return item["sha"], base64.b64decode(item["content"]).decode("utf-8")


def update(feed):
    info = json.loads(feed)
    version, size = info["versionName"], info["bytes"]
    require(info["packageName"] == "jp.nagi.keyboard" and re.fullmatch(VERSION, version)
            and type(size) is int and 0 < size <= 192 * 1024 * 1024
            and re.fullmatch("[a-f0-9]{64}", info["sha256"]), "Invalid release information")
    repo = api("")
    require(repo["id"] == 1512297418 and repo["full_name"] == REPO
            and repo["visibility"] == "public" and repo["default_branch"] == "main", "Wrong repository")
    sha, text = read_guide()
    match = LINK.match(text, text.index("**[凪キーボード"))
    require(match and tuple(map(int, match[1].split("."))) <= tuple(map(int, version.split("."))),
            "Unexpected or newer download link")
    name = f"Nagi-{version}.apk"
    link = (f"**[凪キーボード {version} をダウンロード（APK、{size / 1_000_000:.1f} MB）]"
            f"({URL}/v{version}/{name})**")
    updated = text[:match.start()] + link + text[match.end():]

    # Recheck the live tag and both assets after reading the current guide.
    latest = api("/releases/latest")
    assets = {a["name"]: (a["size"], a["digest"]) for a in latest["assets"] if a["state"] == "uploaded"}
    require(latest["tag_name"] == "v" + version and not latest["draft"] and not latest["prerelease"]
            and len(latest["assets"]) == 2 and assets == {
                name: (size, "sha256:" + info["sha256"]),
                "latest.json": (len(feed), "sha256:" + hashlib.sha256(feed).hexdigest())
            }, "The signed files are not the current release")
    if updated == text:
        print("Download link already current")
        return
    result = api("/contents/README.md", {
        "branch": "main", "sha": sha, "message": f"Update download link to v{version}",
        "content": base64.b64encode(updated.encode("utf-8")).decode("ascii")
    })
    for delay in (0, 1, 3):
        time.sleep(delay)
        if read_guide() == (result["content"]["sha"], updated):
            print("Download link verified")
            return
    raise ValueError("Cannot verify the updated guide")


if __name__ == "__main__":
    update(Path(sys.argv[1]).read_bytes())
