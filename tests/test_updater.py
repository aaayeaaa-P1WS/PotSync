#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
检查更新 / 自更新模块测试
========================

- 版本号解析与比较（v 前缀 / 缺段补零 / 数值比较）
- version.json 与 GitHub Release 两种响应解析
- 本地 HTTP 服务器实测 check_for_update（有更新 / 已最新 / 未配置 / GitHub API 路径）
- download_update 下载落地（复用隧道模块下载器）
- make_update_bat 自更新批处理内容

运行：
    python tests/test_updater.py
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 本机开启系统代理时，强制本地回环地址直连（urllib 读取该变量）
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))

import updater  # noqa: E402
from version import APP_VERSION  # noqa: E402

ROUTES: dict = {}
RANGE_ROUTES: set = set()   # 这些路径支持 Range（206 / 416），模拟真实镜像


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = ROUTES.get(self.path)
        if body is None:
            self.send_error(404)
            return
        rng = self.headers.get("Range")
        if rng and self.path in RANGE_ROUTES:
            try:
                start = int(rng.split("=", 1)[1].split("-", 1)[0])
            except (IndexError, ValueError):
                self.send_error(400)
                return
            if start >= len(body):
                self.send_error(416)        # 续传起点超出文件大小
                return
            self.send_response(206)
            self.send_header("Content-Range",
                             f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            self.wfile.write(body[start:])
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # 静默
        pass


def main() -> int:
    # ---------- 版本号解析与比较 ----------
    assert updater.parse_version("v1.2.3") == (1, 2, 3)
    assert updater.parse_version("1.2") == (1, 2, 0)
    assert updater.parse_version("") == (0, 0, 0)
    assert updater.parse_version("V2.0.1") == (2, 0, 1)
    assert updater.is_newer("v99.0.0")
    assert not updater.is_newer(APP_VERSION)
    assert not updater.is_newer("0.0.1")
    assert updater.is_newer("1.10.0", "1.9.0")      # 数值比较而非字典序
    assert not updater.is_newer("1.9.0", "1.10.0")
    print("PASS  版本号解析与比较（v 前缀 / 缺段补零 / 数值比较）")

    # ---------- 响应解析 ----------
    info = updater._parse_version_json(
        {"version": "2.0.0", "url": "http://x/PotSync.exe", "notes": "n"})
    assert info.version == "2.0.0" and info.url.endswith("PotSync.exe")
    assert info.notes == "n"
    try:
        updater._parse_version_json({"version": "2.0.0"})
        raise AssertionError("缺少 url 字段应抛 ValueError")
    except ValueError:
        pass

    rel = {"tag_name": "v2.1.0", "body": "修复若干问题",
           "assets": [
               {"name": "other-tool.exe",
                "browser_download_url": "http://x/other.exe"},
               {"name": "PotSync.exe",
                "browser_download_url": "http://x/PotSync.exe"},
               {"name": "PotSync.exe.sha256",
                "browser_download_url": "http://x/PotSync.exe.sha256"}]}
    info = updater._parse_github_release(rel)
    assert info.version == "v2.1.0"
    assert info.url.endswith("PotSync.exe")          # 优先名字含 potsync 的资产
    assert info.notes == "修复若干问题"
    assert info.sha256_url.endswith("PotSync.exe.sha256")   # 识别校验和资产
    rel2 = dict(rel, assets=[{"name": "other-tool.exe",
                              "browser_download_url": "http://x/other.exe"}])
    info2 = updater._parse_github_release(rel2)
    assert info2.url.endswith("other.exe")
    assert info2.sha256_url == ""
    try:
        updater._parse_github_release({"tag_name": "v1", "assets": []})
        raise AssertionError("无 exe 资产应抛 ValueError")
    except ValueError:
        pass
    # 2.7.0：主资产是安装包，优先选它并匹配同名校验和
    rel3 = {"tag_name": "v2.7.0", "body": "安装包",
            "assets": [
                {"name": "PotSync-Setup-2.7.0.exe",
                 "browser_download_url": "http://x/PotSync-Setup-2.7.0.exe"},
                {"name": "PotSync-Setup-2.7.0.exe.sha256",
                 "browser_download_url": "http://x/PotSync-Setup-2.7.0.exe.sha256"},
                {"name": "PotSync-2.7.0.exe",
                 "browser_download_url": "http://x/PotSync-2.7.0.exe"},
                {"name": "other-tool.exe",
                 "browser_download_url": "http://x/other.exe"}]}
    info_setup = updater._parse_github_release(rel3)
    assert info_setup.url.endswith("PotSync-Setup-2.7.0.exe"), "优先安装包资产"
    assert info_setup.sha256_url.endswith("PotSync-Setup-2.7.0.exe.sha256")
    rel4 = dict(rel3, assets=[a for a in rel3["assets"] if "Setup" not in a["name"]])
    info_old = updater._parse_github_release(rel4)
    assert info_old.url.endswith("PotSync-2.7.0.exe"), "没有安装包时仍兼容旧 exe"
    assert updater.is_installer(info_setup.url) is True
    assert updater.is_installer(info_old.url) is False
    args = updater.installer_args(Path("C:/u/PotSync-Setup-2.7.0.exe"),
                                  Path("C:/app/PotSync"))
    assert args[0].endswith("PotSync-Setup-2.7.0.exe")
    assert "/DIR=C:\\app\\PotSync" in args, args
    assert "/SILENT" not in args and "/AUTOUPDATE=1" not in args, \
        "自动更新也要走完整安装向导，不能静默安装"

    class _DummyPopen:
        calls = []

        def __init__(self, *a, **kw):
            _DummyPopen.calls.append((a, kw))

    orig_popen = updater.subprocess.Popen
    updater.subprocess.Popen = _DummyPopen
    try:
        updater.apply_and_restart(Path("C:/app/PotSync/PotSync.exe"),
                                  Path("C:/u/PotSync-Setup-2.7.0.exe"), old_pid=1)
    finally:
        updater.subprocess.Popen = orig_popen
    assert len(_DummyPopen.calls) == 1
    argv = _DummyPopen.calls[0][0][0]
    assert argv[0].endswith("PotSync-Setup-2.7.0.exe") and "/SILENT" not in argv
    assert "/DIR=C:\\app\\PotSync" in argv
    print("PASS  2.7.0 安装包资产识别 / 完整安装向导参数 / apply_and_restart 走安装包")

    # version.json 可内联 sha256
    info3 = updater._parse_version_json(
        {"version": "2.0.0", "url": "http://x/PotSync.exe",
         "sha256": "ab" * 32})
    assert info3.sha256 == "ab" * 32
    print("PASS  version.json / GitHub Release 响应解析（缺字段报错、优先 PotSync.exe 资产、识别校验和）")

    # ---------- 本地 HTTP 服务器实测 ----------
    fake_exe = b"MZ" + b"\0" * 1_200_000            # >1MB，满足 expected_min
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    ROUTES.update({
        "/version.json": json.dumps({
            "version": "99.0.0", "url": f"{base}/PotSync.exe",
            "notes": "新功能与修复"}).encode(),
        "/version-old.json": json.dumps({
            "version": "0.0.1", "url": f"{base}/PotSync.exe"}).encode(),
        "/repos/o/r/releases/latest": json.dumps({
            "tag_name": "v98.0.0", "body": "github 更新说明",
            "assets": [{"name": "PotSync.exe",
                        "browser_download_url": f"{base}/PotSync.exe"}]}).encode(),
        "/PotSync.exe": fake_exe,
    })
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # 有新版本（version.json 直链）
        info = updater.check_for_update({"update_url": f"{base}/version.json"})
        assert info is not None and info.version == "99.0.0"
        assert info.url == f"{base}/PotSync.exe" and info.notes == "新功能与修复"

        # 已是最新
        assert updater.check_for_update(
            {"update_url": f"{base}/version-old.json"}) is None

        # 未配置更新源（默认仓库也置空时才报错）
        orig_repo = updater.DEFAULT_UPDATE_REPO
        updater.DEFAULT_UPDATE_REPO = ""
        try:
            updater.check_for_update({})
            raise AssertionError("未配置更新源应抛 ValueError")
        except ValueError as exc:
            assert "未配置更新源" in str(exc)
        finally:
            updater.DEFAULT_UPDATE_REPO = orig_repo

        # GitHub Release 路径（API 地址指向本地服务器）
        orig_api = updater.GITHUB_API
        updater.GITHUB_API = base + "/repos/{repo}/releases/latest"
        updater.DEFAULT_UPDATE_REPO = "o/r"
        try:
            info = updater.check_for_update({})           # 走内置默认仓库
            assert info is not None and info.version == "v98.0.0"
            assert info.notes == "github 更新说明"
            info = updater.check_for_update({"update_repo": "o/r"})  # cfg 覆盖
            assert info is not None and info.version == "v98.0.0"
        finally:
            updater.GITHUB_API = orig_api
            updater.DEFAULT_UPDATE_REPO = orig_repo

        # configured_source 描述（默认仓库兜底）
        assert updater.configured_source({}) == f"github.com/{orig_repo}"
        updater.DEFAULT_UPDATE_REPO = ""
        assert updater.configured_source({}) is None
        updater.DEFAULT_UPDATE_REPO = orig_repo
        assert updater.configured_source(
            {"update_repo": "o/r"}) == "github.com/o/r"
        assert updater.configured_source(
            {"update_url": "http://x/v.json"}) == "http://x/v.json"
        print("PASS  check_for_update（有更新 / 已最新 / 未配置 / GitHub API 路径）")

        # ---------- 下载落地 ----------
        dst = ROOT / "tests" / "_tmp_PotSync-new.exe"
        dst.unlink(missing_ok=True)
        seen = []
        updater.download_update(
            updater.UpdateInfo("99.0.0", f"{base}/PotSync.exe"),
            dst, status=seen.append)
        assert dst.read_bytes() == fake_exe
        assert seen, "下载进度回调应被调用"
        dst.unlink()
        print("PASS  download_update 下载落地（1.2MB 内容一致 + 进度回调）")

        # ---------- 完整性校验 ----------
        import hashlib
        good_hash = hashlib.sha256(fake_exe).hexdigest()
        bad_exe = b"MZ" + b"\xFF" * 1_200_000
        ROUTES["/PotSync.exe.sha256"] = f"{good_hash}  PotSync.exe\n".encode()
        ROUTES["/bad.exe"] = bad_exe
        RANGE_ROUTES.update({"/PotSync.exe", "/bad.exe"})

        # 1) 带 sha256 的正常下载：校验通过
        dst.unlink(missing_ok=True)
        updater.download_update(
            updater.UpdateInfo("99.0.0", f"{base}/PotSync.exe",
                               sha256_url=f"{base}/PotSync.exe.sha256"), dst)
        assert dst.read_bytes() == fake_exe
        dst.unlink()
        print("PASS  校验通过：sha256 与文件一致")

        # 2) 旧版本脏残留自愈：残留头部是错误字节，续传拼接后校验失败
        #    → 自动删除并从头完整下载，最终内容必须完好
        dst.write_bytes(b"\x00" * 600_000)       # 错误头部（假残留）
        updater.download_update(
            updater.UpdateInfo("99.0.0", f"{base}/PotSync.exe",
                               sha256_url=f"{base}/PotSync.exe.sha256"), dst)
        assert dst.read_bytes() == fake_exe, "脏残留拼接后应自愈为完整文件"
        dst.unlink()
        print("PASS  脏残留自愈：续传拼接损坏 → 校验失败 → 重新完整下载")

        # 3) 持续损坏（镜像劫持/文件被改）：重试后仍不一致 → 报错且不替换
        dst.unlink(missing_ok=True)
        try:
            updater.download_update(
                updater.UpdateInfo("99.0.0", f"{base}/bad.exe",
                                   sha256=good_hash), dst)
            raise AssertionError("持续损坏应抛 RuntimeError")
        except RuntimeError as exc:
            assert "校验失败" in str(exc)
        assert not dst.exists(), "校验失败的文件必须删除，不得进入替换流程"
        print("PASS  持续损坏防护：重试仍不一致则报错，残留已删除")

        # 4) 残留比新文件还大：服务器 416 → 自动从头完整下载
        dst.write_bytes(b"\x00" * (len(fake_exe) + 5000))
        updater.download_update(
            updater.UpdateInfo("99.0.0", f"{base}/PotSync.exe"), dst)
        assert dst.read_bytes() == fake_exe, "416 后应重新完整下载"
        dst.unlink()
        print("PASS  416 处理：续传起点超出文件大小 → 从头重新下载")
    finally:
        srv.shutdown()
        srv.server_close()

    # ---------- 自更新脚本 ----------
    script = updater.make_update_script(
        Path("C:/app/O'Brien/PotSync.exe"),
        Path("C:/app/O'Brien/PotSync-2.2.1.exe"),
        old_pid=4242)
    try:
        body = script.read_text(encoding="utf-8-sig")
        assert "@@" not in body, "占位符必须全部替换"
        assert "O''Brien" in body, "PowerShell 单引号需转义"
        assert "WaitForExit(60000)" in body, "按 PID 等旧进程退出"
        assert "$oldPid = 4242" in body
        assert "Copy-Item -LiteralPath $new -Destination $tmp -Force" in body
        assert '$bak = "$old.bak"' in body, "先改名留底再顶替"
        assert "Move-Item -LiteralPath $bak -Destination $old -Force" in body, "失败要回滚"
        assert "-WorkingDirectory $dir" in body, "启动时指定工作目录"
        assert "Start-Sleep -Seconds 10" in body, "启动后观察 10 秒稳定性"
        assert "Get-FileHash" in body, "复制与顶替后都要做哈希校验"
        assert "Restore-Backup" in body, "启动失败或校验不一致要回滚旧版本"
        assert "Unblock-File" in body, "下载文件要先去掉网络来源标记"
        assert "$waits = @(3, 6, 10, 15)" in body, "启动失败要多次退避重试"
        assert "MessageBox" in body, "失败要有可见提示"
        assert script.read_bytes().startswith(bytes([0xEF, 0xBB, 0xBF])), "PS 5.1 需要 BOM"
    finally:
        script.unlink(missing_ok=True)
    print("PASS  make_update_script（PID 等待 / 哈希校验 / 改名顶替与回滚 / 多次退避重启 / 失败提示）")

    assert updater.update_log_path().name == "update.log"
    assert updater.updates_dir().name == "updates"
    print("PASS  更新日志与安装包目录约定")

    print("PASS  launch_flags（CREATE_NO_WINDOW / 不用 DETACHED_PROCESS）")
    flags = updater.launch_flags()
    assert flags & 0x08000000, "缺少 CREATE_NO_WINDOW"
    assert not flags & 0x00000008, "不能使用 DETACHED_PROCESS"
    assert flags & 0x00000200, "应该带 CREATE_NEW_PROCESS_GROUP"

    print("\n全部通过 ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
