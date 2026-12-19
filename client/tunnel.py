#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
内网穿透（公网隧道）管理
========================

主机模式下，把本机内嵌中继服务器暴露到公网，让异地好友直连加入。

三种免注册公共隧道，程序同时尝试、谁先可用用谁：

1. Cloudflare Quick Tunnel（cloudflared，约 30MB）
   → 生成 https://xxx.trycloudflare.com，WebSocket 走 wss://…:443
2. bore.pub 公共隧道（bore，约 2MB）
   → 生成 bore.pub:端口，纯 TCP 转发，走 ws://
3. Pinggy（系统自带 ssh，走 443 端口）
   → 生成 https://xxx.run.pinggy-free.link，免登录隧道约 60 分钟后过期

并发竞速的好处：不同网络对不同服务商的连通性差别很大，串行尝试会把
「最坏 35+120 秒再乘份数」变成用户看到的「创建房间一直转圈」。

TunnelManager 在独立线程中管理下载、启动、输出解析与进程回收，
通过回调向外通知（GUI 里请用 Qt 信号转投主线程）。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import queue
import re
import select
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import netdl
from typing import Callable, Optional

log = logging.getLogger("potsync.tunnel")

BIN_DIR = Path.home() / ".potsync" / "bin"
SSH_DIR = Path.home() / ".potsync" / "ssh"
HEALTH_FILE = Path.home() / ".potsync" / "tunnel_health.json"
HEALTH_TTL_S = 30 * 60.0
STARTUP_TIMEOUT = 35          # 等待隧道给出公网地址的最长秒数（单次尝试）
PUBLIC_ENDPOINT_TIMEOUT = 120  # 实测新域名 DNS 可能超过 60 秒才生效
RACE_STARTUP_S = 18.0         # 竞速时每种方式最多等多久拿到地址
RACE_VERIFY_S = 22.0          # 竞速时拿到地址后最多校验多久（含外部验证 8 秒）
RACE_TOTAL_S = 42.0
RACE_HTTPS_GRACE = 3.0           # TCP 兜底前等 HTTPS 入口的时间上限
RACE_HTTPS_GRACE_PENDING = 6.0   # 已拿到 HTTPS 地址、正在校验时的宽限
REBUILD_LIMIT = 4               # 看护线程自动重建次数上限，超过就停手等用户点重试

CLOUDFLARED_URL = ("https://github.com/cloudflare/cloudflared/releases/"
                   "latest/download/cloudflared-windows-amd64.exe")
BORE_URL = ("https://github.com/ekzhang/bore/releases/download/"
            "v0.6.0/bore-v0.6.0-x86_64-pc-windows-msvc.zip")

TRYCF_RE = re.compile(r"https://([a-z0-9-]+\.trycloudflare\.com)")
BORE_RE = re.compile(r"([a-z0-9.-]*bore\.pub):(\d+)")

# 系统代理（system proxy 类软件，如 CMYNetwork）适配开关；
# 测试或其他调用方可以整体关掉，回退到纯直连逻辑。
PROXY_ENABLED = True
EXTERNAL_VERIFY_ENABLED = True
EXTERNAL_VERIFY_URL = "https://api.allorigins.win/get?url={q}"


def system_proxy_url() -> str:
    """读取系统代理并归一化成 http://host:port；没有或仅 SOCKS 返回 ""。

    Windows 上 urllib.request.getproxies() 读的是 Internet Settings
    （ProxyEnable / ProxyServer），正好是 "系统代理" 模式写入的位置。
    """
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return ""
    if not isinstance(proxies, dict):
        return ""
    for key in ("https", "http", "all"):
        proxy = str(proxies.get(key) or "").strip()
        if not proxy:
            continue
        if "://" not in proxy:
            proxy = "http://" + proxy
        scheme = proxy.split("://", 1)[0].lower()
        if scheme.startswith("socks"):
            return ""                     # ProxyBridge 只支持 HTTP CONNECT
        if scheme in ("http", "https"):
            return proxy.rstrip("/")
    return ""


def _with_proxy_env(env: dict, proxy: str) -> dict:
    """复制一份环境变量并写入代理设置（Go 写的 cloudflared 认这些变量）。"""
    out = dict(env or {})
    if not proxy:
        return out
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        out[key] = proxy
    items = []
    for key in ("NO_PROXY", "no_proxy"):
        for part in str(out.get(key) or "").split(","):
            part = part.strip()
            if part and part not in items:
                items.append(part)
    # 本机内嵌中继必须直连，别被自己的代理绕一圈
    for host in ("localhost", "127.0.0.1", "::1"):
        if host not in items:
            items.append(host)
    joined = ",".join(items)
    out["NO_PROXY"] = joined
    out["no_proxy"] = joined
    return out


class ProxyBridge:
    """本机监听端口 → HTTP 代理 CONNECT → 固定目标 host:port。

    bore / pinggy 的子进程只认直连地址，不会读系统代理设置；让它们连
    127.0.0.1:<bridge_port>，由这里通过代理隧道转发到服务商。
    """

    def __init__(self, target_host: str, target_port: int, proxy: str) -> None:
        self.target_host = target_host
        self.target_port = int(target_port)
        self.proxy = (proxy or "").strip()
        self.provider_name = ""
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._port = 0
        self._stop_evt = threading.Event()
        self._lock = threading.Lock()
        self._conns: set = set()

    def start(self) -> int:
        """开始监听并返回本机端口；没有代理时什么也不做，返回 0。"""
        if not self.proxy:
            return 0
        if self._sock is not None:
            return self._port
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("127.0.0.1", 0))
            srv.listen(16)
            srv.settimeout(0.5)
        except OSError:
            srv.close()
            raise
        self._sock = srv
        self._port = srv.getsockname()[1]
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._accept_loop, name="potsync-proxy-bridge", daemon=True)
        self._thread.start()
        return self._port

    def stop(self) -> None:
        """关闭监听与所有转发中的连接；可重复调用。"""
        self._stop_evt.set()
        srv, self._sock = self._sock, None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        with self._lock:
            conns = list(self._conns)
            self._conns.clear()
        for sock in conns:
            self._close_socket(sock)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.8)
        self._thread = None
        self._port = 0

    def _accept_loop(self) -> None:
        while not self._stop_evt.is_set():
            srv = self._sock
            if srv is None:
                return
            try:
                client, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(
                target=self._handle, args=(client,),
                name="potsync-proxy-bridge-conn", daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        upstream: Optional[socket.socket] = None
        with self._lock:
            self._conns.add(client)
        try:
            if self._stop_evt.is_set():
                return
            upstream, rest = self._open_tunnel()
            with self._lock:
                self._conns.add(upstream)
            if rest:
                client.sendall(rest)
            self._pump(client, upstream)
        except Exception as exc:
            log.debug("代理桥接连接失败: %s", exc)
        finally:
            for sock in (client, upstream):
                if sock is None:
                    continue
                with self._lock:
                    self._conns.discard(sock)
                self._close_socket(sock)

    def _open_tunnel(self) -> tuple:
        parsed = urllib.parse.urlsplit(
            self.proxy if "://" in self.proxy else "http://" + self.proxy)
        proxy_host = parsed.hostname or ""
        proxy_port = parsed.port or (
            443 if parsed.scheme.lower() == "https" else 80)
        upstream = socket.create_connection((proxy_host, proxy_port), timeout=10)
        try:
            target = f"{self.target_host}:{self.target_port}"
            lines = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
            if parsed.username is not None:
                user = urllib.parse.unquote(parsed.username)
                password = urllib.parse.unquote(parsed.password or "")
                token = base64.b64encode(
                    f"{user}:{password}".encode("utf-8")).decode("ascii")
                lines.append(f"Proxy-Authorization: Basic {token}")
            upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 65536:
                chunk = upstream.recv(4096)
                if not chunk:
                    break
                buf += chunk
            head, sep, rest = buf.partition(b"\r\n\r\n")
            status = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            parts = status.split()
            if not sep or len(parts) < 2 or parts[1] != "200":
                raise OSError(f"代理 CONNECT 失败：{status or '无响应'}")
            upstream.settimeout(None)
            return upstream, rest
        except Exception:
            self._close_socket(upstream)
            raise

    def _pump(self, client: socket.socket, upstream: socket.socket) -> None:
        socks = [client, upstream]
        while not self._stop_evt.is_set():
            try:
                readable, _, _ = select.select(socks, [], [], 0.5)
            except (OSError, ValueError):
                return
            for src in readable:
                dst = upstream if src is client else client
                try:
                    data = src.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                try:
                    dst.sendall(data)
                except OSError:
                    return

    @staticmethod
    def _close_socket(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


def _load_health() -> dict:
    try:
        data = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _mark_health(name: str, ok: bool) -> None:
    """记录隧道方式的可用性：被网络拦截的方式 6 小时内不再尝试。"""
    try:
        data = _load_health()
        if ok:
            data.pop(name, None)
        else:
            data[name] = time.time()
        HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        HEALTH_FILE.write_text(json.dumps(data, ensure_ascii=False),
                               encoding="utf-8")
    except Exception as exc:
        log.debug("记录隧道可用性失败: %s", exc)


class PublicEndpoint:
    """隧道公网入口。host/port 供客户端连接；display 供展示与复制。"""

    def __init__(self, host: str, port: int, provider: str,
                 kind: str = "", unverified: bool = False,
                 external_verified: bool = False) -> None:
        self.host = host
        self.port = port
        self.provider = provider
        self.kind = kind or ("https" if provider in ("cloudflared", "pinggy")
                             else "tcp")
        # 地址已分配、但本机网络访问不到该域名（被墙）时为 True：
        # 入口大概率对异地的朋友可用，只是本机测不出来。
        self.unverified = unverified
        # 本机直连/代理都失败，但经第三方从公网确认返回 PotSync 中继。
        self.external_verified = external_verified

    @property
    def display(self) -> str:
        if self.provider in ("cloudflared", "pinggy"):
            return f"https://{self.host}"
        return f"{self.host}:{self.port}"

    def __repr__(self) -> str:
        return f"PublicEndpoint({self.host}:{self.port} via {self.provider})"


BUNDLED_NAMES = {"cloudflared": "cloudflared.exe", "bore": "bore.exe"}


def _bundled_bin(name: str) -> Optional[Path]:
    """打包进主程序的隧道组件（PyInstaller 解包到 _MEIPASS/bin）。"""
    exe = BUNDLED_NAMES.get(name)
    if not exe:
        return None
    import sys
    bases = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(Path(meipass) / "bin")
    here = Path(__file__).resolve().parent
    bases.append(here / "bin")
    bases.append(here / "resources" / "bin")
    for base in bases:
        candidate = base / exe
        if candidate.exists():
            return candidate
    return None


class TunnelProvider:
    """一种隧道方式：二进制获取 + 启动命令 + 输出解析。"""

    name = "base"
    kind = "https"          # https: 用 HTTP GET 校验；tcp: 用 TCP 连接校验
    requires_registration = False
    # 控制服务器（host, port）：竞速前先做一次 TCP 探测，
    # 被网络拦掉的直接跳过，省得白等十几秒。
    control = None

    def binary(self) -> Path:
        raise NotImplementedError

    def ensure_binary(self, status: Callable[[str], None]) -> Path:
        bundled = _bundled_bin(self.name)
        if bundled is not None:
            return bundled
        exe = self.binary()
        if exe.exists():
            return exe
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        self.download(exe, status)
        return exe

    def download(self, exe: Path, status: Callable[[str], None]) -> None:
        raise NotImplementedError

    def command(self, exe: Path, local_port: int,
                bridge_port: Optional[int] = None) -> list:
        raise NotImplementedError

    def parse_line(self, line: str) -> Optional[PublicEndpoint]:
        raise NotImplementedError

    def registration_ready(self, line: str) -> bool:
        """公网地址之外，是否还要求底层隧道先注册到服务商。"""
        return True


class CloudflaredProvider(TunnelProvider):
    name = "cloudflared"
    control = ("region1.v2.argotunnel.com", 7844)
    requires_registration = True

    def binary(self) -> Path:
        return BIN_DIR / "cloudflared.exe"

    def download(self, exe: Path, status: Callable[[str], None]) -> None:
        status("正在下载 cloudflared（约 30MB，仅首次）…")
        _download_file(CLOUDFLARED_URL, exe.with_suffix(".tmp"), status)
        exe.with_suffix(".tmp").replace(exe)

    def command(self, exe: Path, local_port: int,
                bridge_port: Optional[int] = None) -> list:
        # --protocol http2：强制走 TCP 7844，规避 UDP/QUIC 被网络阻断的情况
        return [str(exe), "tunnel", "--url", f"http://127.0.0.1:{local_port}",
                "--protocol", "http2", "--no-autoupdate"]

    def parse_line(self, line: str) -> Optional[PublicEndpoint]:
        m = TRYCF_RE.search(line)
        if m:
            return PublicEndpoint(m.group(1), 443, self.name)
        return None

    def registration_ready(self, line: str) -> bool:
        # 地址会在边缘连接注册前打印。过早访问会触发代理 TLS 错误或本地
        # DNS 负缓存，造成明明隧道已注册却仍长时间等待。
        return "Registered tunnel connection" in line


class BoreProvider(TunnelProvider):
    name = "bore"
    control = ("bore.pub", 7835)
    kind = "tcp"
    bridge_target = ("bore.pub", 7835)

    def binary(self) -> Path:
        return BIN_DIR / "bore.exe"

    def download(self, exe: Path, status: Callable[[str], None]) -> None:
        status("正在下载 bore（约 2MB，仅首次）…")
        tmp_zip = exe.with_suffix(".zip")
        _download_file(BORE_URL, tmp_zip, status)
        with zipfile.ZipFile(tmp_zip) as z:
            for n in z.namelist():
                if n.lower().endswith("bore.exe"):
                    exe.write_bytes(z.read(n))
                    break
            else:
                raise RuntimeError("bore 压缩包中未找到 bore.exe")
        tmp_zip.unlink(missing_ok=True)

    def command(self, exe: Path, local_port: int,
                bridge_port: Optional[int] = None) -> list:
        if bridge_port:
            # 经 ProxyBridge 连 bore.pub:7835；输出的公网地址仍是 bore.pub:<port>
            return [str(exe), "local", str(local_port),
                    "--to", f"127.0.0.1:{int(bridge_port)}"]
        return [str(exe), "local", str(local_port), "--to", "bore.pub"]

    def parse_line(self, line: str) -> Optional[PublicEndpoint]:
        # 错误日志也含 bore.pub:7835；只接受明确的成功监听行。
        if not re.search(r"\blistening\s+at\b", line, re.IGNORECASE):
            return None
        m = BORE_RE.search(line)
        if m:
            return PublicEndpoint(m.group(1), int(m.group(2)), self.name)
        return None


class PinggyProvider(TunnelProvider):
    """Pinggy：借用系统 OpenSSH 的远程转发，走 443 端口，抗封锁能力好。

    首次运行时程序自己生成一对 ed25519 密钥（Pinggy 只要求有公钥即可），
    免登录隧道的公网地址形如 https://xxx.run.pinggy-free.link，
    大约 60 分钟后过期（到期后需要重新建立，界面会提示）。
    """

    name = "pinggy"
    control = ("a.pinggy.io", 443)
    kind = "https"
    bridge_target = ("a.pinggy.io", 443)
    PINGGY_RE = re.compile(
        r"https://([a-z0-9-]+\.(?:run\.pinggy-free\.link|free\.pinggy\.net))")
    ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

    def binary(self) -> Path:
        found = shutil.which("ssh")
        if found:
            return Path(found)
        return Path(r"C:\Windows\System32\OpenSSH\ssh.exe")

    def ensure_binary(self, status: Callable[[str], None]) -> Path:
        ssh = self.binary()
        if not ssh.exists():
            raise RuntimeError("系统缺少 OpenSSH 客户端（ssh.exe），无法使用 Pinggy")
        self._ensure_key(status)
        return ssh

    @staticmethod
    def key_path() -> Path:
        return SSH_DIR / "id_ed25519"

    def _ensure_key(self, status: Callable[[str], None]) -> None:
        key = self.key_path()
        if key.exists():
            return
        SSH_DIR.mkdir(parents=True, exist_ok=True)
        keygen = shutil.which("ssh-keygen") or str(
            Path(r"C:\Windows\System32\OpenSSH\ssh-keygen.exe"))
        if not Path(keygen).exists():
            raise RuntimeError("系统缺少 ssh-keygen，无法生成 Pinggy 密钥")
        status("正在生成隧道密钥（仅首次）…")
        proc = subprocess.run(
            [keygen, "-q", "-t", "ed25519", "-N", "", "-C", "potsync",
             "-f", str(key)],
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0 or not key.exists():
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"生成隧道密钥失败：{detail or proc.returncode}")

    def command(self, exe: Path, local_port: int,
                bridge_port: Optional[int] = None) -> list:
        cmd = [
            str(exe), "-T", "-p", str(int(bridge_port)) if bridge_port else "443",
            "-i", str(self.key_path()),
            "-o", "StrictHostKeyChecking=no",
            "-o", "LogLevel=ERROR",
            "-o", "UserKnownHostsFile=NUL",
            "-o", "BatchMode=yes",
            "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3",
        ]
        if bridge_port:
            # 实际连本机 ProxyBridge；主机名别名保持 a.pinggy.io 的主机密钥语义
            cmd += ["-o", "HostName=127.0.0.1",
                    "-o", "HostKeyAlias=a.pinggy.io"]
        # 反向转发目标必须写死 IPv4 回环：Windows 的 ssh 会把 localhost 先解析成
        # ::1，而内嵌中继只监听 127.0.0.1，隧道看着建好了、请求却到不了本地
        # 服务（表现为 Pinggy 那侧直接断开）。写 127.0.0.1 才会真正转发。
        cmd += ["-R", f"0:127.0.0.1:{local_port}", "a.pinggy.io"]
        return cmd

    def parse_line(self, line: str) -> Optional[PublicEndpoint]:
        clean = self.ANSI_RE.sub("", line)
        m = self.PINGGY_RE.search(clean)
        if m:
            return PublicEndpoint(m.group(1), 443, self.name)
        return None


PROVIDERS = [CloudflaredProvider(), BoreProvider(), PinggyProvider()]


# GitHub 下载在部分网络环境下不稳定，按序尝试直连与公共镜像
GH_MIRRORS = ["", "https://ghfast.top/", "https://gh-proxy.com/",
              "https://mirror.ghproxy.com/"]


def _candidate_urls(url: str) -> list:
    return netdl.candidate_urls(url)


def _download_file(url: str, dst: Path,
                   status: Optional[Callable[[str], None]] = None,
                   expected_min: int = 100_000) -> None:
    netdl.fetch(url, dst, status=status, expected_min=expected_min)


def _ws_probe(host: str, port, kind: str, timeout: float = 6.0,
              proxy: Optional[str] = None):
    """用 WebSocket 协议探测公网入口是不是 PotSync 中继。

    比「HTTP 正文里有没有 PotSync」可靠得多：别人的网页也能返回 200，
    只有真正的中继才会对 {"type":"ping"} 回 {"type":"pong"}。
    """
    try:
        from websockets.sync.client import connect as ws_connect
    except Exception:  # websockets 太旧时退回 HTTP 标记校验
        return False, ""
    if kind == "https":
        uri = f"wss://{host}/"
    else:
        uri = f"ws://{host}:{port}/"
    kwargs = dict(open_timeout=timeout, close_timeout=1,
                  max_size=65536,
                  additional_headers={"User-Agent": "PotSync/1.0"})
    if proxy is not None:
        kwargs["proxy"] = proxy
    try:
        with ws_connect(uri, **kwargs) as ws:
            ws.send(json.dumps({"type": "ping", "t": int(time.time() * 1000)}))
            reply = json.loads(ws.recv(timeout=timeout))
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if isinstance(reply, dict) and reply.get("type") == "pong":
        return True, ""
    return False, f"公网响应的协议不匹配（{str(reply)[:60]}）"


def _ws_probe_bounded(host: str, port, kind: str, timeout: float,
                      proxy: Optional[str] = None):
    """在独立线程里跑 _ws_probe，保证 DNS/握手卡住时也不会超出预算。"""
    box = {}

    def work():
        try:
            box["r"] = _ws_probe(host, port, kind, timeout=timeout,
                                 proxy=proxy)
        except Exception as exc:
            box["r"] = (False, f"{type(exc).__name__}: {exc}")

    t = threading.Thread(target=work, name="potsync-ws-probe", daemon=True)
    t.start()
    t.join(max(0.2, timeout))
    if t.is_alive():
        return False, "公网探测超时（网络无响应）"
    return box.get("r", (False, "公网探测未返回结果"))


def _external_verify(endpoint: PublicEndpoint, timeout: float = 8.0) -> bool:
    """从公网第三方抓取服务访问入口，确认它返回的是 PotSync 中继。

    用于「本机网络连不上（DNS/TLS 被拦）但公网可达」的场景：
    只要抓取结果正文里含 PotSync 标记，就认为隧道确实已经可用。
    """
    if not EXTERNAL_VERIFY_ENABLED or getattr(endpoint, "kind", "") != "https":
        return False
    url = EXTERNAL_VERIFY_URL.format(
        q=urllib.parse.quote("https://%s/" % endpoint.host, safe=""))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "PotSync/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(262144)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw)
    except Exception as exc:
        log.info("%s 外部校验失败: %s: %s", endpoint.host,
                 type(exc).__name__, exc)
        return False
    contents = data.get("contents") if isinstance(data, dict) else None
    if isinstance(contents, str) and "PotSync" in contents:
        endpoint.external_verified = True
        return True
    log.info("%s 外部校验未发现 PotSync 标记", endpoint.host)
    return False


class TunnelManager:
    """按优先级尝试各隧道提供商，拿到公网入口后回调。

    on_ready(endpoint: PublicEndpoint)
    on_error(message: str)        —— 所有提供商都失败
    on_status(message: str)       —— 进度提示（下载/连接中等）
    所有回调都在隧道线程中触发，GUI 里请转投主线程。
    """

    def __init__(self,
                 on_ready: Callable[[PublicEndpoint], None],
                 on_error: Callable[[str], None],
                 on_status: Optional[Callable[[str], None]] = None,
                 retry_delays: Optional[tuple] = None) -> None:
        self._on_ready = on_ready
        self._on_error = on_error
        self._on_status = on_status or (lambda m: None)
        self.endpoint: Optional[PublicEndpoint] = None
        self._proc: Optional[subprocess.Popen] = None
        self._winner_proc: Optional[subprocess.Popen] = None
        self._last_errors = ""
        self._verification_error = ""
        # bore / pinggy 经系统代理时使用的本机 ProxyBridge 列表
        self._bridges: list = []

        self._local_port = 0
        self._preferred: Optional[str] = None
        self._watch_thread: Optional[threading.Thread] = None
        self._gen = 0
        self._rebuilds = 0
        self._live: dict = {}
        self._errors: list = []
        self._thread: Optional[threading.Thread] = None
        self._stopped = threading.Event()
        # None => 旧语义（首轮 + 立刻再试一次）；元组则按秒数排队重试，
        # 主程序传 (30, 90, 180)，网络恢复后能自动接上。
        self._retry_delays = retry_delays
        self.retry_round = 0

    @property
    def running(self) -> bool:
        proc = self._winner_proc
        return proc is not None and proc.poll() is None

    def start(self, local_port: int, preferred: Optional[str] = None) -> None:
        """并发尝试所有隧道方式，最先校验通过的胜出。

        preferred：上次成功的 provider 名字，仅用于提速（先启动它），
        不再串行依赖它。
        """
        if self._thread and self._thread.is_alive():
            return
        self._gen += 1
        self._stopped = threading.Event()
        self.endpoint = None
        self._errors = []
        self._rebuilds = 0
        self._local_port = local_port
        self._preferred = preferred
        gen = self._gen
        self._thread = threading.Thread(
            target=self._run, args=(local_port, preferred),
            name="potsync-tunnel", daemon=True)
        self._thread.start()
        watcher = self._watch_thread
        if watcher is None or not watcher.is_alive():
            self._watch_thread = threading.Thread(
                target=self._watch, args=(gen, local_port),
                name="potsync-tunnel-watch", daemon=True)
            self._watch_thread.start()

    def stop(self) -> None:
        # 换代 + 置停止位：旧看护线程看到 gen 变化或 stopped 就会退出，
        # 不会在用户离开房间之后继续后台重建通道。
        self._gen += 1
        self._stopped.set()
        for name, proc in list(self._live.items()):
            self._terminate_process(proc)
        self._live.clear()
        proc = self._proc
        if proc is not None:
            self._terminate_process(proc)
        self._proc = None
        self._winner_proc = None
        self.endpoint = None
        self._stop_bridges(None)
        watcher = self._watch_thread
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(0.8)
        self._watch_thread = None

    def reset_rebuilds(self) -> None:
        """用户主动点「重试公网」时重置自动重建计数。"""
        self._rebuilds = 0

    # ---------- 内部 ----------

    def _watch(self, gen: int, local_port: int) -> None:
        """公网通道进程掉线时自动重建（pinggy 60 分钟过期、网络切换等）。

        gen 是本轮 start() 的代号：stop() 会 +1，线程发现代号不符立即退出，
        避免「已经离开房间了还在后台不停重建通道」。
        """
        import time as _time
        down_since = 0.0
        while gen == self._gen and not self._stopped.is_set():
            _time.sleep(3.0)
            if gen != self._gen or self._stopped.is_set():
                return
            if self.endpoint is None:
                down_since = 0.0
                continue
            proc = self._winner_proc
            alive = proc is not None and proc.poll() is None
            if alive:
                down_since = 0.0
                continue
            now = _time.monotonic()
            if down_since == 0.0:
                down_since = now
                log.warning("公网通道已断开，准备重建")
                self._on_status("公网通道已断开，正在重建…")
                continue
            if now - down_since < 2.0:
                continue
            if self._thread is not None and self._thread.is_alive():
                continue
            if self._rebuilds >= REBUILD_LIMIT:
                log.warning("自动重建已失败 %s 次，停止重试", self._rebuilds)
                self._on_error("公网入口多次重建失败，请检查网络后点「重试公网」")
                return
            self._rebuilds += 1
            log.info("重建公网通道（第 %s 次，local_port=%s）", self._rebuilds, local_port)
            self.endpoint = None
            self._winner_proc = None
            self._thread = threading.Thread(
                target=self._run, args=(local_port, self._preferred),
                name="potsync-tunnel", daemon=True)
            self._thread.start()
            down_since = 0.0

    @staticmethod
    def _control_reachable(provider, timeout: float = 3.0) -> tuple:
        """控制端口能否连上；返回 (ok, 说明)。"""
        target = getattr(provider, "control", None)
        if not target:
            return True, ""
        host, port = target
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                return True, ""
        except OSError as exc:
            # 系统代理模式下，本机直连不通不代表子进程走代理也连不上；
            # 不在这里拦掉，交给隧道进程自己试。
            if PROXY_ENABLED and system_proxy_url():
                return True, ""
            return False, f"{host}:{port} 连不上（{type(exc).__name__}，多半是网络拦截）"

    def _providers_for(self, preferred: Optional[str]) -> list:
        health = _load_health()
        now = time.time()
        items = []
        for p in PROVIDERS:
            ts = float(health.get(p.name, 0) or 0)
            if ts > now + 60 or now - ts > HEALTH_TTL_S:
                items.append(p)
        if not items:
            items = list(PROVIDERS)
        if preferred:
            items.sort(key=lambda p: 0 if p.name == preferred else 1)
        return items

    def _run(self, local_port: int, preferred: Optional[str] = None) -> None:
        """整体竞速；首轮全部失败时换一批入口再试一次。"""
        for attempt in (1, 2):
            if self._stopped.is_set():
                return
            if self._run_once(local_port, preferred):
                return
            if attempt == 1:
                log.warning("首轮公网通道全部失败，稍后重试")
                self._on_status("首轮没有打通，正在换一个入口重试…")
                for _ in range(5):
                    if self._stopped.is_set():
                        return
                    time.sleep(0.1)
        delays = self._retry_delays
        if delays:
            for delay in delays:
                if self._stopped.is_set():
                    return
                self.retry_round += 1
                self._on_status(
                    f"公网入口没打通，{delay} 秒后再试；局域网现在就能用")
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    if self._stopped.is_set():
                        return
                    time.sleep(0.2)
                if self._run_once(local_port, preferred):
                    return
        if not self._stopped.is_set():
            self._on_error(getattr(self, "_last_errors", "所有隧道方式均失败"))

    def _run_once(self, local_port: int, preferred: Optional[str] = None) -> bool:
        """一轮并发竞速；返回 True 表示已成功或已停止。"""
        providers = self._providers_for(preferred)
        if not providers:
            self._on_error("没有可用的隧道方式")
            return True
        results: "queue.Queue" = queue.Queue()
        threads = []
        https_threads = []
        reachable = []
        for provider in providers:
            ok, why = self._control_reachable(provider)
            if ok:
                reachable.append(provider)
            else:
                log.warning("%s 跳过：%s", provider.name, why)
                results.put(("fail", provider.name, why))
        if not reachable:
            self._last_errors = "；".join(
                f"{p.name}: 控制端口不可达" for p in providers)
            self._on_status("当前网络把所有隧道服务都拦了")
            return False
        providers = reachable
        names = "、".join(p.name for p in providers)
        self._on_status(f"正在同时尝试 {names} …")
        for provider in providers:
            name = provider.name
            if name == "pinggy":
                exe = provider.binary()
                if not exe.exists():
                    results.put(("fail", name, "系统缺少 OpenSSH 客户端"))
                    continue
            t = threading.Thread(
                target=self._race_one, args=(provider, local_port, results),
                name=f"potsync-tunnel-{name}", daemon=True)
            t.start()
            threads.append(t)
            if provider.kind == "https":
                https_threads.append(t)

        deadline = time.monotonic() + RACE_TOTAL_S
        endpoint = None
        soft = None
        fallback = None
        fallback_at = 0.0
        https_pending = set()
        errors = []
        while time.monotonic() < deadline and not self._stopped.is_set():
            item = None
            try:
                item = results.get(timeout=0.2)
            except queue.Empty:
                pass
            if item is not None:
                if item[0] == "pending":
                    https_pending.add(item[1])
                elif item[0] == "soft":
                    soft = item[1]
                    log.warning("%s 入口已建立但未通过自测，先记为兜底",
                                soft.provider)
                elif item[0] == "ok":
                    ep = item[1]
                    if ep.kind == "https":
                        endpoint = ep
                        break
                    if fallback is None:
                        fallback = ep
                        fallback_at = time.monotonic()
                        log.info("TCP 兜底入口已就绪：%s，等待 HTTPS 入口", ep.display)
                else:
                    https_pending.discard(item[1])
                    errors.append(f"{item[1]}: {item[2]}")
            all_done = all(not t.is_alive() for t in threads)
            if fallback is None and soft is not None and all_done:
                log.warning("没有可验证的入口，采用未自测的 %s 入口", soft.provider)
                endpoint = soft
                break
            if fallback is not None and all_done:
                log.info("HTTPS 入口未就绪，使用 TCP 兜底：%s（%s）",
                         fallback.display, "；".join(errors) or "无错误")
                endpoint = fallback
                break
            if item is None and all_done:
                break
            if fallback is not None:
                waited = time.monotonic() - fallback_at
                no_hope = all(not t.is_alive() for t in threads)
                grace = (RACE_HTTPS_GRACE_PENDING if https_pending
                         else RACE_HTTPS_GRACE)
                https_alive = any(t.is_alive() for t in https_threads)
                if no_hope or (not https_pending and not https_alive):
                    grace = 0.0
                if waited >= grace or no_hope:
                    log.info("HTTPS 入口未就绪，使用 TCP 兜底：%s（%s）",
                             fallback.display, "；".join(errors) or "无错误")
                    endpoint = fallback
                    break
        if endpoint is None and soft is not None:
            endpoint = soft
        if self._stopped.is_set():
            self._cleanup_losers(None)
            return True
        if endpoint is None:
            for t in threads:
                t.join(timeout=0.2)
            self._cleanup_losers(None)
            self._last_errors = "；".join(errors) or "所有隧道方式均失败"
            log.warning("本轮公网通道未打通：%s", self._last_errors)
            return False
        self._cleanup_losers(endpoint.provider)
        # 记住胜出的进程：_watch 靠它判断公网通道是否还活着。
        # 以前这里忘了赋值，导致 _winner_proc 永远是 None —— 入口刚就绪 3 秒后
        # 就被 watcher 判成“已断开”，于是无限重建、每次换一个新端口。
        winner = self._live.get(endpoint.provider)
        if winner is None or winner.poll() is not None:
            self._cleanup_losers(None)
            self._last_errors = f"{endpoint.provider} 入口进程已退出"
            log.warning("公网入口进程在就绪前退出：%s", endpoint.display)
            return False
        self._winner_proc = winner
        self._proc = winner
        self.endpoint = endpoint
        self._on_ready(endpoint)
        return True

    def _race_one(self, provider, local_port, results) -> None:
        name = provider.name
        if self._stopped.is_set():
            return
        try:
            endpoint = self._run_provider(
                provider, local_port,
                startup_budget=min(STARTUP_TIMEOUT, RACE_STARTUP_S))
            if endpoint is None:
                if not self._stopped.is_set():
                    results.put(("fail", name, "未获取到公网地址"))
                self._terminate_named(name)
                return
            if self._stopped.is_set():
                self._terminate_named(name)
                return
            if endpoint.kind == "https" and not self._stopped.is_set():
                results.put(("pending", name))
            self._on_status(f"{name} 已分配地址，正在校验公网连通性…")
            verified = self._verify_endpoint(
                endpoint, timeout=min(PUBLIC_ENDPOINT_TIMEOUT, RACE_VERIFY_S),
                proc=self._live.get(name))
            if not verified:
                reason = getattr(self, "_verification_error", "公网地址未生效")
                network_level = any(
                    key in reason for key in
                    ("域名", "TLS", "RemoteDisconnected", "10054", "timed out",
                     "超时", "Connection reset", "handshake"))
                if endpoint.kind == "https" and network_level:
                    # 本机访问不到 ≠ 朋友访问不到：免费隧道域名在国内常被拦，
                    # 但隧道本身已经建好。这里按「已建立、未自测」接受，
                    # 由用户让好友实际试一次，比直接报失败有用。
                    endpoint.unverified = True
                    log.warning("%s 入口已建立，但本机自测失败（%s），"
                                "按未自测接受", name, reason)
                    self._on_status(
                        f"{name} 入口已建立，但本机网络测不通（异地可能可用）")
                    results.put(("soft", endpoint))
                    return
                if "域名" in reason or "TLS" in reason:
                    _mark_health(name, ok=False)
                results.put(("fail", name, reason))
                self._terminate_named(name)
                return
            log.info("%s 入口校验通过：%s", name, endpoint.display)
            _mark_health(name, ok=True)
            results.put(("ok", endpoint))
        except Exception as exc:
            log.warning("%s 隧道失败: %s", name, exc)
            if not self._stopped.is_set():
                results.put(("fail", name, str(exc)))
            self._terminate_named(name)

    def _terminate_named(self, name: str) -> None:
        proc = self._live.pop(name, None)
        if proc is not None:
            self._terminate_process(proc)
        if self._proc is proc:
            self._proc = None
        self._drop_bridges(name)

    def _cleanup_losers(self, keep: Optional[str]) -> None:
        for name, proc in list(self._live.items()):
            if keep is not None and name == keep:
                continue
            self._terminate_process(proc)
            self._live.pop(name, None)
        self._stop_bridges(keep)

    def _stop_bridge(self, bridge: Optional[ProxyBridge]) -> None:
        if bridge is None:
            return
        try:
            bridge.stop()
        finally:
            try:
                self._bridges.remove(bridge)
            except ValueError:
                pass

    def _stop_bridges(self, keep: Optional[str] = None) -> None:
        """停掉所有不属于 keep 的代理桥；keep=None 表示全部停掉。"""
        for bridge in list(self._bridges):
            if keep is not None and getattr(bridge, "provider_name", "") == keep:
                continue
            self._stop_bridge(bridge)

    def _drop_bridges(self, name: str) -> None:
        for bridge in list(self._bridges):
            if getattr(bridge, "provider_name", "") == name:
                self._stop_bridge(bridge)

    @staticmethod
    def _open_public_url(req, timeout: int, direct: bool):
        """公网预检同时支持直连和系统代理，便于与实际客户端路径互备。"""
        if direct:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            return opener.open(req, timeout=timeout)
        return urllib.request.urlopen(req, timeout=timeout)

    def _verify_endpoint(self, endpoint: PublicEndpoint,
                         timeout: Optional[float] = None,
                         proc: Optional[subprocess.Popen] = None) -> bool:
        """注册完成后验证公网入口；直连、系统代理、外部验证任一可用即可。"""
        self._on_status("隧道连接已就绪，验证公网入口…")
        started = time.monotonic()
        budget = PUBLIC_ENDPOINT_TIMEOUT if timeout is None else timeout
        deadline = started + budget
        last_error = "尚未收到公网响应"
        next_progress = started + 10
        attempt = 0
        hard_fail = 0
        external_tried = False
        external_reserve = 8.0
        can_external = bool(EXTERNAL_VERIFY_ENABLED) and \
            getattr(endpoint, "kind", "") == "https"

        def try_external() -> bool:
            nonlocal external_tried
            if external_tried or not can_external or self._stopped.is_set():
                return False
            external_tried = True
            self._on_status("本机无法直连入口，正在经公网第三方验证…")
            ext_timeout = max(1.0, min(external_reserve,
                                       deadline - time.monotonic()))
            if _external_verify(endpoint, timeout=ext_timeout):
                log.info("%s 公网校验通过（外部验证），用时 %.1f 秒",
                         endpoint.host, time.monotonic() - started)
                return True
            return False

        while time.monotonic() < deadline and not self._stopped.is_set():
            alive_check = proc if proc is not None else self._proc
            if alive_check is not None and alive_check.poll() is not None:
                last_error = f"隧道进程已退出（退出码 {alive_check.returncode}）"
                self._verification_error = last_error
                log.warning("%s 公网校验中止：%s", endpoint.host, last_error)
                return False
            attempt += 1
            ws_budget = max(0.4, min(4.0, deadline - time.monotonic()))
            ws_ok, ws_err = _ws_probe_bounded(
                endpoint.host, endpoint.port,
                getattr(endpoint, "kind", "") or endpoint.provider,
                timeout=ws_budget)
            if ws_ok:
                elapsed = time.monotonic() - started
                log.info("%s 公网校验通过（WebSocket 握手），用时 %.1f 秒",
                         endpoint.host, elapsed)
                return True
            if ws_err:
                last_error = ws_err
            # 直连探测失败后，显式经系统代理再走一次 WebSocket 握手
            proxy = system_proxy_url() if PROXY_ENABLED else ""
            if proxy and not self._stopped.is_set():
                proxy_budget = max(0.4, min(4.0, deadline - time.monotonic()))
                p_ok, p_err = _ws_probe_bounded(
                    endpoint.host, endpoint.port,
                    getattr(endpoint, "kind", "") or endpoint.provider,
                    timeout=proxy_budget, proxy=proxy)
                if p_ok:
                    elapsed = time.monotonic() - started
                    log.info("%s 公网校验通过（WebSocket 握手·系统代理），"
                             "用时 %.1f 秒", endpoint.host, elapsed)
                    return True
                if p_err:
                    last_error = f"系统代理: {p_err}"
            if getattr(endpoint, "kind", "") == "https" or endpoint.provider == "cloudflared":
                route_errors = []
                routes = [("直连", True)]
                if PROXY_ENABLED:
                    routes.append(("系统代理", False))
                for route, direct in routes:
                    try:
                        req = urllib.request.Request(
                            f"https://{endpoint.host}/",
                            headers={"User-Agent": "PotSync/1.0"})
                        with self._open_public_url(req, timeout=8, direct=direct) as resp:
                            body = resp.read(256)
                        if b"PotSync" in body:
                            elapsed = time.monotonic() - started
                            log.info("%s 公网校验通过（%s），用时 %.1f 秒",
                                     endpoint.host, route, elapsed)
                            return True
                        route_errors.append(f"{route}: 公网响应不是 PotSync 中继服务")
                        log.debug("公网校验返回非中继内容: %r", body[:160])
                    except Exception as exc:
                        route_errors.append(f"{route}: {type(exc).__name__}: {exc}")
                last_error = "；".join(route_errors)
                blob = last_error.lower()
                hard = False
                if "getaddrinfo" in blob or "name or service not known" in blob:
                    hard_fail += 1
                    if hard_fail >= 2:
                        self._verification_error = "域名无法解析（该服务可能被网络拦截）"
                        hard = True
                elif ("remotedisconnected" in blob or "ssl" in blob
                      or "connection reset" in blob or "handshake" in blob):
                    hard_fail += 1
                    if hard_fail >= 2:
                        self._verification_error = "TLS 连接被中断（该服务可能被网络拦截）"
                        hard = True
                if hard:
                    # 旧逻辑到这里就直接放弃：先给外部验证一次机会再收工
                    if try_external():
                        return True
                    log.warning("%s 本机直连与外部验证均失败，放弃该方式",
                                endpoint.host)
                    return False
            else:
                try:
                    import socket as _sock
                    with _sock.create_connection((endpoint.host, endpoint.port),
                                                 timeout=8) as sock:
                        sock.sendall(
                            b"GET / HTTP/1.0\r\nHost: "
                            + endpoint.host.encode("ascii", "ignore")
                            + b"\r\n\r\n")
                        data = b""
                        while len(data) < 512:
                            chunk = sock.recv(512)
                            if not chunk:
                                break
                            data += chunk
                    if b"PotSync" in data:
                        return True
                    last_error = "公网响应不是 PotSync 中继服务"
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
            log.debug("公网校验第 %d 次失败: %s", attempt, last_error)
            now = time.monotonic()
            # 外部验证约需 8 秒：临近截止前先让出这段时间，失败后可继续本机重试
            if (can_external and not external_tried
                    and now >= deadline - external_reserve):
                if try_external():
                    return True
            now = time.monotonic()
            if now >= next_progress:
                self._on_status(
                    f"等待公网地址生效… 已等待 {int(now - started)} 秒；"
                    f"最近结果：{last_error}")
                next_progress = now + 10
            self._stopped.wait(min(2, max(0, deadline - now)))
        if can_external and not external_tried and not self._stopped.is_set():
            if try_external():
                return True
        self._verification_error = last_error
        if not self._stopped.is_set():
            log.warning("%s 公网校验超时: %s", endpoint.host, last_error)
        return False

    def _run_provider(self, provider: TunnelProvider,
                      local_port: int,
                      startup_budget: Optional[float] = None) -> Optional[PublicEndpoint]:
        exe = provider.ensure_binary(self._on_status)
        if self._stopped.is_set():
            return None
        # 系统代理模式下：子进程加代理环境变量；bore / pinggy 不认代理，
        # 另起一个本机 ProxyBridge 并经它连服务商（--to / -p 指向桥端口）。
        proxy = system_proxy_url() if PROXY_ENABLED else ""
        bridge: Optional[ProxyBridge] = None
        env = None
        try:
            if proxy:
                target = getattr(provider, "bridge_target", None)
                bridge_port = 0
                if target:
                    # 同一 provider 重建时可能留着上一轮的桥，先收掉
                    self._drop_bridges(provider.name)
                    bridge = ProxyBridge(target[0], int(target[1]), proxy)
                    bridge.provider_name = provider.name
                    bridge_port = bridge.start()
                    if bridge_port:
                        self._bridges.append(bridge)
                    else:
                        bridge = None
                env = _with_proxy_env(os.environ.copy(), proxy)
                if bridge is not None:
                    command = provider.command(exe, local_port,
                                               bridge_port=bridge_port)
                else:
                    command = provider.command(exe, local_port)
            else:
                command = provider.command(exe, local_port)
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            self._stop_bridge(bridge)
            raise
        self._live[provider.name] = proc
        self._proc = proc
        budget = STARTUP_TIMEOUT if startup_budget is None else startup_budget
        deadline = time.monotonic() + budget
        endpoint: Optional[PublicEndpoint] = None
        output = queue.Queue()
        # 单独读管道：即使进程完全静默，主线程仍能执行超时与退出检查。
        reader = threading.Thread(target=self._read_output, args=(proc, output),
                                  name=f"potsync-{provider.name}-output", daemon=True)
        reader.start()
        tail = []
        candidate: Optional[PublicEndpoint] = None
        try:
            while not self._stopped.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    stage = "完成隧道注册" if candidate is not None else "获取到公网地址"
                    raise TimeoutError(f"{budget:.0f} 秒内未{stage}")
                if proc.poll() is not None and output.empty():
                    detail = "；".join(tail[-3:]) or "无输出"
                    raise RuntimeError(
                        f"隧道进程提前退出（{proc.returncode}）：{detail}")
                try:
                    line = output.get(timeout=min(0.25, remaining))
                except queue.Empty:
                    continue
                if line is None:
                    detail = "；".join(tail[-3:]) or "无输出"
                    try:
                        returncode = proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        returncode = None
                    state = (f"退出码 {returncode}" if returncode is not None
                             else "进程仍在运行")
                    raise RuntimeError(f"隧道输出已结束（{state}）：{detail}")
                line = line.strip()
                if line:
                    log.debug("[%s] %s", provider.name, line)
                    tail.append(line)
                    del tail[:-8]
                if candidate is None:
                    candidate = provider.parse_line(line)
                    if candidate is not None and provider.requires_registration:
                        self._on_status("公网地址已分配，等待隧道连接注册…")
                if candidate is not None and provider.registration_ready(line):
                    candidate.kind = provider.kind
                    endpoint = candidate
                    return endpoint
            return None
        finally:
            if endpoint is None:
                self._terminate_process(proc)
                self._stop_bridge(bridge)
                if self._live.get(provider.name) is proc:
                    self._live.pop(provider.name, None)
                if self._proc is proc:
                    self._proc = None
                reader.join(timeout=1)
            else:
                # 保活进程，同时继续排空日志队列，避免长跑后内存增长。
                threading.Thread(target=self._drain_output, args=(output,),
                                 name=f"potsync-{provider.name}-drain",
                                 daemon=True).start()

    @staticmethod
    def _drain_output(output: queue.Queue) -> None:
        while True:
            try:
                if output.get() is None:
                    return
            except Exception:
                return

    @staticmethod
    def _read_output(proc: subprocess.Popen, output: queue.Queue) -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                output.put(line)
        except Exception as exc:
            log.debug("读取隧道输出失败: %s", exc)
        finally:
            output.put(None)

    @staticmethod
    def _terminate_process(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=0.6)
        except Exception as exc:
            log.debug("回收隧道进程失败: %s", exc)

    def _kill_current(self) -> None:
        proc = self._proc
        if proc is not None:
            self._terminate_process(proc)
            self._proc = None


if __name__ == "__main__":
    # 手动联调：python tunnel.py <本地端口>
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(message)s")
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765

    mgr = TunnelManager(
        on_ready=lambda ep: print(f"\n公网入口: {ep.display}  ({ep!r})\n"),
        on_error=lambda e: print(f"\n隧道失败: {e}\n"),
        on_status=lambda s: print(f"[状态] {s}"))
    mgr.start(port)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        mgr.stop()
