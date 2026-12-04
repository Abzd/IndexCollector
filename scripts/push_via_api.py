#!/usr/bin/env python3
"""push_via_api.py — 通过 api.github.com 复刻本地提交（等效 git push）。

适用场景：本机 github.com 直连不稳定（代理 502 / schannel 断连），
但 api.github.com 可达时，用 GitHub Git Data API 把本地领先的提交
原样复刻到远端分支，尽量保持 commit sha 与本地完全一致。

用法：
    python scripts/push_via_api.py                 # 推送 origin/main 落后的本地提交
    python scripts/push_via_api.py --dry-run      # 只列出待推送提交，不改动远端
    python scripts/push_via_api.py --branch main

Token 来源（按优先级，均不打印、不写入仓库、不写入 remote URL）：
    1. 环境变量 GITHUB_TOKEN / GH_TOKEN
    2. C:/Users/Administrator/.workbuddy/credentials/github_indexcollector_pat
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN_FILE = Path("C:/Users/Administrator/.workbuddy/credentials/github_indexcollector_pat")
API = "https://api.github.com"


def git(*args: str) -> bytes:
    p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {p.stderr.decode('utf-8', 'replace')[:300]}")
    return p.stdout


def load_token() -> str:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    if TOKEN_FILE.exists():
        val = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if val:
            return val
    sys.exit(f"找不到 GitHub token：请设置 GITHUB_TOKEN 或写入 {TOKEN_FILE}")


def api(method: str, path: str, token: str, payload=None, *, allow_404: bool = False):
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "IndexCollector-Push",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    for attempt in range(2):  # 失败重试一次
        req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:400]
            if e.code == 404 and allow_404:
                return None
            if attempt == 0 and e.code >= 500:
                time.sleep(1)
                continue
            sys.exit(f"API {method} {path} -> {e.code}: {body}")
        except Exception as e:  # noqa: BLE001
            if attempt == 0:
                time.sleep(1)
                continue
            sys.exit(f"API {method} {path} 失败: {type(e).__name__}: {e}")


def parse_owner_repo(url: str) -> tuple[str, str]:
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", url.strip())
    if not m:
        sys.exit(f"无法从 remote URL 解析 owner/repo: {url}")
    return m.group(1), m.group(2)


def person(line: str, kind: str) -> dict:
    m = re.match(rf"^{kind} (.*) <([^>]*)> (\d+) ([+-]\d{{4}})$", line)
    if not m:
        sys.exit(f"无法解析 {kind} 行: {line}")
    name, email, ts, tz = m.groups()
    sign = 1 if tz[0] == "+" else -1
    offset = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * sign
    dt = datetime.fromtimestamp(int(ts), tz=timezone(offset)).isoformat()
    return {"name": name, "email": email, "date": dt}


def replicate(commit: str, parent: str, base: str, token: str) -> str:
    raw = git("cat-file", "commit", commit)
    header, _, message = raw.partition(b"\n\n")
    lines = header.decode("utf-8").splitlines()
    local_tree = next(l.split()[1] for l in lines if l.startswith("tree "))
    author_line = next(l for l in lines if l.startswith("author "))
    committer_line = next(l for l in lines if l.startswith("committer "))
    if any(l.startswith("gpgsig") for l in lines):
        print("  警告：该提交带 GPG 签名，API 无法复刻签名，commit sha 会与本地不同")

    entries = []
    for rec in git("-c", "core.quotepath=false", "ls-tree", "-r", "-z", commit).split(b"\x00"):
        if not rec:
            continue
        meta, path_bytes = rec.split(b"\t", 1)
        mode, typ, sha = meta.decode("ascii").split()
        if typ != "blob" or mode not in ("100644", "100755"):
            sys.exit(f"不支持的 tree entry（子模块/符号链接）: {meta!r}")
        path = path_bytes.decode("utf-8")
        if api("GET", f"{base}/git/blobs/{sha}", token, allow_404=True) is None:
            blob = git("cat-file", "blob", sha)
            created = api("POST", f"{base}/git/blobs", token, {
                "content": base64.b64encode(blob).decode("ascii"),
                "encoding": "base64",
            })
            if created["sha"] != sha:
                sys.exit(f"blob sha 不一致: {path}")
        entries.append({"path": path, "mode": mode, "type": "blob", "sha": sha})

    tree = api("POST", f"{base}/git/trees", token, {"tree": entries})
    if tree["sha"] != local_tree:
        sys.exit(f"tree sha 不一致: local={local_tree[:8]} remote={tree['sha'][:8]}")

    created = api("POST", f"{base}/git/commits", token, {
        "message": message.decode("utf-8"),
        "tree": tree["sha"],
        "parents": [parent],
        "author": person(author_line, "author"),
        "committer": person(committer_line, "committer"),
    })
    return created["sha"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--branch", default="main")
    ap.add_argument("--owner", default=None)
    ap.add_argument("--repo", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    token = load_token()
    owner, repo = args.owner, args.repo
    if not owner or not repo:
        owner, repo = parse_owner_repo(git("remote", "get-url", "origin").decode().strip())
    base = f"/repos/{owner}/{repo}"

    ref = api("GET", f"{base}/git/ref/heads/{args.branch}", token)
    remote_sha = ref["object"]["sha"]
    try:
        git("cat-file", "-e", remote_sha + "^{commit}")
    except RuntimeError:
        sys.exit("远端 head 不在本地对象库，历史可能分叉，请人工检查后再推")

    commits = git("rev-list", "--reverse", f"{remote_sha}..HEAD").decode().split()
    if not commits:
        print(f"远端 {owner}/{repo}:{args.branch} 已是最新（{remote_sha[:8]}），无需推送")
        return

    print(f"待推送 {len(commits)} 个提交: " + ", ".join(c[:8] for c in commits))
    if args.dry_run:
        return

    parent = remote_sha
    for c in commits:
        new_sha = replicate(c, parent, base, token)
        flag = "sha 一致" if new_sha == c else "sha 不同（内容一致）"
        print(f"  {c[:8]} -> {new_sha[:8]}  {flag}")
        parent = new_sha

    result = api("PATCH", f"{base}/git/refs/heads/{args.branch}", token, {"sha": parent, "force": False})
    final = result["object"]["sha"]
    remote_tree = api("GET", f"{base}/git/commits/{final}", token)["tree"]["sha"]
    local_tree = git("rev-parse", "HEAD^{tree}").decode().strip()
    local_head = git("rev-parse", "HEAD").decode().strip()
    print(f"远端 {args.branch} = {final[:8]}；tree 与本地一致: {remote_tree == local_tree}")
    if final != local_head:
        print("远端 commit sha 与本地不同。若需对齐本地历史（确认无未提交改动）：")
        print(f"  git -C {ROOT} fetch origin && git -C {ROOT} reset --hard origin/{args.branch}")


if __name__ == "__main__":
    main()
