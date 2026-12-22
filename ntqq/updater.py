# -*- coding: utf-8 -*-
"""
updater —— macOS 应用内检查更新与安全替换（零外部依赖）。

安全约束：
1. 默认更新源为项目官方仓库 shiroko20061214/shijian（可通过 SHIJIAN_UPDATE_REPO 覆盖）；
2. 严格按 CPU 架构（arm64 / x86_64）唯一匹配 .dmg 资产，无唯一匹配或缺少 SHA-256 校验清单时禁用安装；
3. 用户确认版本与安装包后，执行安装前再次核对发行记录，若版本或包变化则中止并提示重新确认；
4. 强制校验下载包 SHA-256，校验挂载后 .app 的 codesign 签名（保留系统安全检查，不剥离 quarantine）；
5. 替换流程严格等待旧进程退出，复制中断或新版启动失败时自动回滚备份，仅在新版确认启动后再清理备份。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

APP_VERSION = "1.2.0"
DEFAULT_REPO = os.environ.get("SHIJIAN_UPDATE_REPO") or "shiroko20061214/shijian"

_ARM64_TOKENS = ("arm64", "aarch64")
_X64_TOKENS = ("x86_64", "amd64", "intel")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _ver_tuple(s: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(s or ""))
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def _normalize_arch(arch: str = "") -> str:
    raw = (arch or platform.machine() or "").strip().lower()
    if raw in _ARM64_TOKENS:
        return "arm64"
    if raw in _X64_TOKENS or raw == "x64":
        return "x86_64"
    return raw or "unknown"


def _current_app_bundle() -> Optional[Path]:
    """若当前以 PyInstaller .app 运行，返回 Shijian.app 路径；否则返回 None。"""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    for p in exe.parents:
        if p.suffix == ".app":
            return p
    return None


def current_version() -> str:
    """优先从当前 .app 的 Info.plist 读取版本号，否则回退到 APP_VERSION。"""
    bundle = _current_app_bundle()
    if bundle:
        plist = bundle / "Contents" / "Info.plist"
        if plist.is_file():
            try:
                data = plistlib.loads(plist.read_bytes())
                ver = str(data.get("CFBundleShortVersionString") or "").strip()
                if ver:
                    return ver
            except Exception:                                 # noqa: BLE001
                pass
    return APP_VERSION


def _http_get_json(url: str, timeout: int = 12) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Shijian/{current_version()}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _http_get_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": f"Shijian/{current_version()}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def select_release_assets(assets: list[dict], arch: str = "") -> dict:
    """
    按 CPU 架构精确筛选唯一 .dmg 与 SHA-256 校验清单。
    绝不因顺序不同选错架构；0 个或多个候选均视为不兼容。
    """
    norm_arch = _normalize_arch(arch)
    if norm_arch == "arm64":
        want_tokens, reject_tokens = _ARM64_TOKENS, _X64_TOKENS
    elif norm_arch == "x86_64":
        want_tokens, reject_tokens = _X64_TOKENS, _ARM64_TOKENS
    else:
        return {
            "arch": norm_arch,
            "dmg_asset": None,
            "sha_asset": None,
            "error": f"不支持的 CPU 架构：{norm_arch}",
        }

    dmg_matches: list[dict] = []
    sha_matches: list[dict] = []
    for a in assets or []:
        name = str(a.get("name") or "").strip()
        low = name.lower()
        if low.endswith(".dmg"):
            has_want = any(tok in low for tok in want_tokens)
            has_reject = any(tok in low for tok in reject_tokens)
            if has_want and not has_reject:
                dmg_matches.append(a)
        elif ("sha256" in low or "checksums" in low) and (
            low.endswith(".txt") or low.endswith(".sha256")
        ):
            sha_matches.append(a)

    # 优先选择包含 macos 或对应架构名的校验文件
    sha_asset = None
    if len(sha_matches) == 1:
        sha_asset = sha_matches[0]
    elif len(sha_matches) > 1:
        mac_shas = [s for s in sha_matches if "macos" in str(s.get("name") or "").lower()]
        arch_shas = [s for s in mac_shas if any(t in str(s.get("name") or "").lower() for t in want_tokens)]
        if len(arch_shas) == 1:
            sha_asset = arch_shas[0]
        elif len(mac_shas) == 1:
            sha_asset = mac_shas[0]

    if len(dmg_matches) == 0:
        return {
            "arch": norm_arch,
            "dmg_asset": None,
            "sha_asset": sha_asset,
            "error": f"该发行版中没有适配当前架构（{norm_arch}）的 .dmg 安装包。",
        }
    if len(dmg_matches) > 1:
        names = ", ".join(str(m.get("name") or "") for m in dmg_matches)
        return {
            "arch": norm_arch,
            "dmg_asset": None,
            "sha_asset": sha_asset,
            "error": f"发现多个适配 {norm_arch} 的 .dmg（{names}），无法唯一匹配，已禁用自动安装。",
        }
    if not sha_asset:
        return {
            "arch": norm_arch,
            "dmg_asset": dmg_matches[0],
            "sha_asset": None,
            "error": "该发行版缺少 SHA-256 校验清单，出于安全考虑已禁用自动安装。",
        }

    return {
        "arch": norm_arch,
        "dmg_asset": dmg_matches[0],
        "sha_asset": sha_asset,
        "error": "",
    }


def parse_sha256_manifest(sha_text: str, filename: str) -> str:
    """从 SHA256SUMS 文本中精确提取目标文件名的 64 位小写 SHA-256 摘要。"""
    target = Path(filename).name
    matches: set[str] = set()
    for line in (sha_text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest = parts[0].strip().lower()
        entry_name = Path(parts[1].strip().lstrip("*")).name
        if entry_name == target and _SHA256_RE.match(digest):
            matches.add(digest)
    if len(matches) != 1:
        return ""
    return next(iter(matches))


def check_update(repo: str = "", arch: str = "") -> dict:
    """检查 GitHub 最新 Release，返回版本对比、唯一匹配资产与校验摘要。"""
    repo = (repo or DEFAULT_REPO).strip()
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    data = _http_get_json(url)
    tag = str(data.get("tag_name") or "").strip()
    cur = current_version()
    cur_v = _ver_tuple(cur)
    new_v = _ver_tuple(tag)
    has_update = bool(tag) and (new_v > cur_v)

    picked = select_release_assets(data.get("assets") or [], arch=arch)
    dmg_asset = picked["dmg_asset"]
    sha_asset = picked["sha_asset"]
    error_reason = picked["error"]

    dmg_name = str(dmg_asset.get("name") or "") if dmg_asset else ""
    dmg_url = str(dmg_asset.get("browser_download_url") or "") if dmg_asset else ""
    sha_name = str(sha_asset.get("name") or "") if sha_asset else ""
    sha_url = str(sha_asset.get("browser_download_url") or "") if sha_asset else ""

    expected_sha256 = ""
    if dmg_asset and sha_asset and sha_url and not error_reason:
        try:
            sha_text = _http_get_text(sha_url)
            expected_sha256 = parse_sha256_manifest(sha_text, dmg_name)
            if not expected_sha256:
                error_reason = f"校验清单（{sha_name}）中未找到 {dmg_name} 的有效 SHA-256 摘要，已禁用自动安装。"
        except Exception as exc:                              # noqa: BLE001
            error_reason = f"读取 SHA-256 校验清单失败：{exc}"

    app_bundle = _current_app_bundle()
    can_self_replace = bool(
        app_bundle and has_update and dmg_url and expected_sha256 and not error_reason
    )

    return {
        "repo": repo,
        "arch": picked["arch"],
        "current": cur,
        "latest": tag or cur,
        "has_update": has_update,
        "notes": str(data.get("body") or "").strip(),
        "html_url": str(data.get("html_url") or f"https://github.com/{repo}/releases"),
        "dmg_name": dmg_name,
        "dmg_url": dmg_url,
        "dmg_size": int(dmg_asset.get("size") or 0) if dmg_asset else 0,
        "sha_name": sha_name,
        "sha_url": sha_url,
        "expected_sha256": expected_sha256,
        "can_self_replace": can_self_replace,
        "incompatible_reason": error_reason,
        "app_bundle": str(app_bundle) if app_bundle else "",
    }


def _download(url: str, dst: Path, total: int = 0,
              progress: Optional[Callable[[dict], None]] = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": f"Shijian/{current_version()}"})
    h = hashlib.sha256()
    got = 0
    with urllib.request.urlopen(req, timeout=60) as resp, dst.open("wb") as out:
        clen = total or int(resp.headers.get("Content-Length") or 0)
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            h.update(chunk)
            got += len(chunk)
            if progress and clen > 0:
                progress({
                    "text": f"正在下载更新… {got // (1024 * 1024)}/{clen // (1024 * 1024)} MB",
                    "pct": min(95.0, 100.0 * got / clen),
                })
    return h.hexdigest()


def _codesign_info(app_path: Path) -> tuple[bool, str, str]:
    """返回 (verify_ok, team_id, err_text)。"""
    v = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app_path)],
        capture_output=True, text=True,
    )
    if v.returncode != 0:
        return False, "", (v.stderr.strip() or v.stdout.strip() or "codesign verify failed")
    d = subprocess.run(
        ["codesign", "-dv", "--verbose=2", str(app_path)],
        capture_output=True, text=True,
    )
    meta = (d.stderr or "") + "\n" + (d.stdout or "")
    team = ""
    for line in meta.splitlines():
        if line.startswith("TeamIdentifier="):
            val = line.split("=", 1)[1].strip()
            if val and val.lower() != "not set":
                team = val
            break
    return True, team, ""


def verify_app_signature(new_app: Path, current_app: Optional[Path] = None) -> None:
    """
    校验新版本 .app 的代码签名；若当前运行版本绑定了正式发布者 TeamIdentifier，
    则要求新版本必须由同一发布者签名。
    """
    ok, new_team, err = _codesign_info(new_app)
    if not ok:
        raise ValueError(f"新版本代码签名校验失败，已中止更新：{err}")
    if current_app and current_app.is_dir():
        cur_ok, cur_team, _ = _codesign_info(current_app)
        if cur_ok and cur_team and new_team != cur_team:
            raise ValueError(
                f"新版本发布者签名与当前版本不一致（当前 {cur_team}，新版 {new_team or '无'}），已中止更新。"
            )


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def transactional_replace(
    app_bundle: Path,
    new_app: Path,
    old_pid: int,
    *,
    wait_timeout: float = 15.0,
    poll_interval: float = 0.25,
    copy_fn: Optional[Callable[[Path, Path], None]] = None,
    launch_fn: Optional[Callable[[Path], bool]] = None,
    pid_alive_fn: Optional[Callable[[int], bool]] = None,
) -> dict:
    """
    原子化替换 + 启动确认 + 自动回滚：
      1. 严格等待旧进程退出；超时仍存活则直接中止，不改动原应用；
      2. 备份旧版到同目录隐藏备份路径；
      3. 复制新版；复制异常/中断时立即恢复备份；
      4. 启动新版并确认启动成功；启动失败时立即移除残损新版并恢复备份；
      5. 仅在新版确认启动成功后才删除备份。
    """
    alive = pid_alive_fn or _pid_alive
    deadline = time.monotonic() + max(0.0, wait_timeout)
    while alive(old_pid):
        if time.monotonic() >= deadline:
            return {"ok": False, "stage": "wait_exit", "error": "旧进程未在规定时间内退出，已取消替换。"}
        time.sleep(poll_interval)

    backup_app = app_bundle.parent / f".{app_bundle.name}.rollback.bak"
    if backup_app.exists():
        shutil.rmtree(backup_app, ignore_errors=True)

    def _default_copy(src: Path, dst: Path) -> None:
        r = subprocess.run(["ditto", str(src), str(dst)], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip() or r.stdout.strip() or "ditto failed")

    def _default_launch(target: Path) -> bool:
        r = subprocess.run(["open", "-n", str(target)], capture_output=True, text=True)
        return r.returncode == 0

    do_copy = copy_fn or _default_copy
    do_launch = launch_fn or _default_launch

    os.replace(app_bundle, backup_app)
    try:
        do_copy(new_app, app_bundle)
    except Exception as exc:                                  # noqa: BLE001
        if app_bundle.exists():
            shutil.rmtree(app_bundle, ignore_errors=True)
        os.replace(backup_app, app_bundle)
        return {"ok": False, "stage": "copy", "rolled_back": True, "error": str(exc)}

    launched = False
    launch_err = ""
    try:
        launched = bool(do_launch(app_bundle))
    except Exception as exc:                                  # noqa: BLE001
        launch_err = str(exc)

    if not launched:
        if app_bundle.exists():
            shutil.rmtree(app_bundle, ignore_errors=True)
        os.replace(backup_app, app_bundle)
        return {
            "ok": False,
            "stage": "launch",
            "rolled_back": True,
            "error": launch_err or "新版本启动失败，已回滚到旧版本。",
        }

    shutil.rmtree(backup_app, ignore_errors=True)
    return {"ok": True, "stage": "done", "rolled_back": False}


def apply_update(
    repo: str = "",
    expected_tag: str = "",
    expected_dmg_name: str = "",
    expected_sha256: str = "",
    progress: Optional[Callable[[dict], None]] = None,
) -> dict:
    """
    下载已确认版本的 DMG、强制校验 SHA-256 与代码签名、静默挂载并安排脱离进程的安全替换与回滚。
    """
    if sys.platform != "darwin":
        raise ValueError("应用内一键更新目前仅支持 macOS 版本。")

    info = check_update(repo)
    if not info.get("has_update"):
        raise ValueError(f"当前已是最新版本（{info['current']}），无需更新。")
    if info.get("incompatible_reason"):
        raise ValueError(info["incompatible_reason"])
    if expected_tag and info["latest"] != expected_tag:
        raise ValueError(
            f"发行记录已变化（你确认的是 {expected_tag}，当前最新为 {info['latest']}），请重新检查并确认后再安装。"
        )
    if expected_dmg_name and info["dmg_name"] != expected_dmg_name:
        raise ValueError(
            f"安装包文件已变化（预期 {expected_dmg_name}，实际 {info['dmg_name']}），请重新检查后再安装。"
        )
    if expected_sha256 and info["expected_sha256"].lower() != expected_sha256.lower():
        raise ValueError("发行版校验摘要已变化，请重新检查并确认后再安装。")
    if not info.get("dmg_url") or not info.get("expected_sha256"):
        raise ValueError("缺少可用的安装包或 SHA-256 校验摘要，已拒绝安装。")

    app_bundle = _current_app_bundle()
    if not app_bundle:
        subprocess.Popen(["open", info["html_url"]])
        return {
            "ok": True,
            "mode": "browser",
            "url": info["html_url"],
            "message": "当前为源码运行模式，已为你打开 Release 页面。",
        }

    tmp_dir = Path(tempfile.mkdtemp(prefix="shijian-update-"))
    dmg_path = tmp_dir / info["dmg_name"]
    if progress:
        progress({"text": f"正在下载 {info['latest']}…", "pct": 5.0})
    actual_sha = _download(info["dmg_url"], dmg_path, info.get("dmg_size", 0), progress)

    if progress:
        progress({"text": "正在校验 SHA-256 完整性…", "pct": 96.0})
    if actual_sha.lower() != info["expected_sha256"].lower():
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ValueError("安装包 SHA-256 校验失败，已中止更新。")

    mount_point = tmp_dir / "mnt"
    mount_point.mkdir(exist_ok=True)
    res = subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount_point), str(dmg_path)],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise RuntimeError(f"挂载安装包失败：{res.stderr.strip() or res.stdout.strip()}")

    new_app = mount_point / "Shijian.app"
    if not new_app.is_dir():
        subprocess.run(["hdiutil", "detach", "-quiet", str(mount_point)], check=False)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise RuntimeError("DMG 镜像中未找到 Shijian.app。")

    if progress:
        progress({"text": "正在校验新版本代码签名…", "pct": 98.0})
    try:
        verify_app_signature(new_app, app_bundle)
    except Exception:
        subprocess.run(["hdiutil", "detach", "-quiet", str(mount_point)], check=False)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    # 脱离进程执行安全替换：严格等旧进程退出、保留系统安全检查、失败自动回滚备份
    pid = os.getpid()
    script_path = tmp_dir / "apply.sh"
    backup_app = app_bundle.parent / f".{app_bundle.name}.rollback.bak"
    script = f"""#!/usr/bin/env bash
set -u
APP={shlex.quote(str(app_bundle))}
NEW_APP={shlex.quote(str(new_app))}
BACKUP={shlex.quote(str(backup_app))}
MNT={shlex.quote(str(mount_point))}
TMP={shlex.quote(str(tmp_dir))}
OLD_PID={pid}

cleanup() {{
  hdiutil detach -quiet "$MNT" 2>/dev/null || true
  rm -rf "$TMP" 2>/dev/null || true
}}
trap cleanup EXIT

EXITED=0
for _ in $(seq 1 60); do
  if ! kill -0 "$OLD_PID" 2>/dev/null; then
    EXITED=1
    break
  fi
  sleep 0.25
done
if [ "$EXITED" -ne 1 ]; then
  exit 1
fi

rm -rf "$BACKUP"
mv "$APP" "$BACKUP" || exit 1

if ! ditto "$NEW_APP" "$APP"; then
  rm -rf "$APP"
  mv "$BACKUP" "$APP"
  exit 1
fi

if ! open -n "$APP"; then
  rm -rf "$APP"
  mv "$BACKUP" "$APP"
  exit 1
fi

rm -rf "$BACKUP"
"""
    script_path.write_text(script, "utf-8")
    os.chmod(script_path, 0o700)
    subprocess.Popen(
        ["/bin/bash", str(script_path)],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {
        "ok": True,
        "mode": "restarting",
        "latest": info["latest"],
        "message": f"正在安装 {info['latest']} 并自动重启…",
    }
