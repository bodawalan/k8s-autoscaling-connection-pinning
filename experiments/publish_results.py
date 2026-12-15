"""Publish compact result files to the `results` branch through the GitHub contents API.

Usage: python publish_results.py SUMMARY_DIR DEST_PREFIX   (env: GITHUB_TOKEN, GITHUB_REPOSITORY)
"""
import base64
import json
import os
import pathlib
import sys
import urllib.request


def put(repo, token, path, data, message):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/contents/{path}",
        method="PUT",
        data=json.dumps({"message": message, "branch": "results",
                         "content": base64.b64encode(data).decode()}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status


if __name__ == "__main__":
    src, prefix = pathlib.Path(sys.argv[1]), sys.argv[2]
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    for f in sorted(src.iterdir()):
        if f.is_file() and f.stat().st_size < 2_000_000:
            print(f.name, put(repo, token, f"{prefix}/{f.name}", f.read_bytes(), f"Phase 1 results {prefix}"))
