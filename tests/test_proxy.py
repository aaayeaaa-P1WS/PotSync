#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
系统代理适配单元测试
====================

不联网：验证系统代理识别、子进程代理环境、WebSocket 代理参数、
外部验证（mock urlopen）、ProxyBridge 的 CONNECT 桥接，以及
bore / pinggy 经代理桥时的命令构造与桥生命周期。

运行：python tests/test_proxy.py
"""

import base64
import json
import select
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))

import tunnel  # noqa: E402


# --------------------------------------------------------------------------- #
# 本地小服务：回声 TCP 服务端 & 最小 HTTP CONNECT 代理
# --------------------------------------------------------------------------- #
class TinyEchoServer:
    """每连接原样回声的本地 TCP 服务端。"""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()
        return self.port

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _serve(conn):
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    return
                conn.sendall(data)
        except OSError:
            pass
        finally:
            conn.close()

    def stop(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass


class TinyConnectProxy:
    """最小 HTTP CONNECT 代理：记录请求头，再把隧道接到本地回声端口。"""

    def __init__(self, record: dict, fixed_target_port: int | None = None):
        self.record = record
        self.fixed_target_port = fixed_target_port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._conns: set = set()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()
        return self.port

    def _loop(self):
        while not self._stop.is_set():
            try:
                client, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self._conns.add(client)
            threading.Thread(target=self._handle, args=(client,),
                             daemon=True).start()

    def _handle(self, client):
        upstream = None
        try:
            client.settimeout(5)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            lines = head.decode("latin-1", "replace").split("\r\n")
            self.record["head"] = lines
            parts = lines[0].split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            target = parts[1]
            _, _, port_text = target.rpartition(":")
            port = self.fixed_target_port or int(port_text)
            upstream = socket.create_connection(("127.0.0.1", port), timeout=5)
            with self._lock:
                self._conns.add(upstream)
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            client.settimeout(None)
            upstream.settimeout(None)
            socks = [client, upstream]
            while not self._stop.is_set():
                try:
                    readable, _, _ = select.select(socks, [], [], 0.2)
                except (OSError, ValueError):
                    break
                done = False
                for src in readable:
                    dst = upstream if src is client else client
                    try:
                        data = src.recv(65536)
                    except OSError:
                        data = b""
                    if not data:
                        done = True
                        break
                    try:
                        dst.sendall(data)
                    except OSError:
                        done = True
                        break
                if done:
                    break
        except OSError:
            pass
        finally:
            for sock in (client, upstream):
                if sock is None:
                    continue
                with self._lock:
                    self._conns.discard(sock)
                try:
                    sock.close()
                except OSError:
                    pass

    def stop(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        with self._lock:
            conns = list(self._conns)
            self._conns.clear()
        for sock in conns:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._thread.join(timeout=1)


def _port_closed(port: int, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.05)
    return False


# --------------------------------------------------------------------------- #
# A. 系统代理识别 / 子进程环境
# --------------------------------------------------------------------------- #
def test_system_proxy_url_choices():
    cases = [
        ({"https": "127.0.0.1:20890", "http": "127.0.0.1:9999",
          "all": "127.0.0.1:8888"}, "http://127.0.0.1:20890"),
        ({"http": "http://127.0.0.1:20890"}, "http://127.0.0.1:20890"),
        ({"all": "127.0.0.1:20890/"}, "http://127.0.0.1:20890"),
        ({"https": "socks5://127.0.0.1:1080"}, ""),
        ({"http": "socks://127.0.0.1:1080"}, ""),
        ({"socks": "socks5://127.0.0.1:1080"}, ""),
        ({"ftp": "http://127.0.0.1:21"}, ""),
        ({}, ""),
    ]
    for proxies, expected in cases:
        with patch.object(tunnel.urllib.request, "getproxies",
                          return_value=proxies):
            got = tunnel.system_proxy_url()
        assert got == expected, (proxies, got, expected)
    with patch.object(tunnel.urllib.request, "getproxies",
                      side_effect=OSError("注册表读不到")):
        assert tunnel.system_proxy_url() == ""
    print("PASS  system_proxy_url：https→http→all 优先、补 scheme、跳过 SOCKS")


def test_with_proxy_env():
    env = {"PATH": "x", "NO_PROXY": "example.com, localhost",
           "no_proxy": "foo.local", "http_proxy": "old"}
    proxy = "http://127.0.0.1:20890"
    out = tunnel._with_proxy_env(env, proxy)
    assert out is not env and env["http_proxy"] == "old" \
        and "HTTP_PROXY" not in env, "不应修改原环境变量"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        assert out[key] == proxy, (key, out[key])
    for key in ("NO_PROXY", "no_proxy"):
        parts = [p.strip() for p in out[key].split(",")]
        for host in ("localhost", "127.0.0.1", "::1",
                     "example.com", "foo.local"):
            assert host in parts, (key, parts)
    assert out["PATH"] == "x"
    same = tunnel._with_proxy_env(env, "")
    assert same == env and same is not env, "无代理时只做拷贝"
    print("PASS  _with_proxy_env：大小写代理变量、保留 NO_PROXY 并加入本机地址")


# --------------------------------------------------------------------------- #
# B. _ws_probe 的 proxy 参数
# --------------------------------------------------------------------------- #
class FakeWS:
    def __init__(self):
        self.sent = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def send(self, data):
        self.sent = data

    def recv(self, timeout=None):
        assert json.loads(self.sent).get("type") == "ping"
        return json.dumps({"type": "pong", "t": 1})


def test_ws_probe_passes_proxy_arg():
    calls = []

    def fake_connect(uri, **kwargs):
        calls.append((uri, kwargs))
        return FakeWS()

    with patch("websockets.sync.client.connect", fake_connect):
        ok, err = tunnel._ws_probe("example.test", 443, "https", timeout=0.5,
                                   proxy="http://127.0.0.1:20890")
        assert ok and err == ""
        uri, kwargs = calls[-1]
        assert uri == "wss://example.test/" and kwargs["proxy"] == \
            "http://127.0.0.1:20890"
        ok2, _ = tunnel._ws_probe("127.0.0.1", 9000, "tcp", timeout=0.5)
        assert ok2
        uri2, kwargs2 = calls[-1]
        assert uri2 == "ws://127.0.0.1:9000/" and "proxy" not in kwargs2, \
            "未指定 proxy 时不应多传参数，保持旧行为"
    print("PASS  _ws_probe 在指定 proxy 时透传 proxy=，默认不传")


# --------------------------------------------------------------------------- #
# C. _verify_endpoint：代理 WebSocket 探测 & 外部验证
# --------------------------------------------------------------------------- #
class FakeJsonResponse:
    def __init__(self, payload):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            return self.payload
        return self.payload[:size]


def _manager():
    return tunnel.TunnelManager(lambda ep: None, lambda err: None,
                                lambda status: None)


def test_verify_endpoint_uses_proxy_ws_probe():
    manager = _manager()
    endpoint = tunnel.PublicEndpoint("blocked.example.test", 443, "cloudflared")
    calls = []

    def fake_bounded(host, port, kind, timeout, proxy=None):
        calls.append(proxy)
        if proxy:
            return True, ""
        return False, "直连失败"

    with patch.object(tunnel, "_ws_probe_bounded", side_effect=fake_bounded), \
            patch.object(tunnel, "PROXY_ENABLED", True), \
            patch.object(tunnel, "system_proxy_url",
                         return_value="http://127.0.0.1:20890"), \
            patch.object(tunnel.TunnelManager, "_open_public_url") as http:
        ok = manager._verify_endpoint(endpoint, timeout=5)
    assert ok is True, "经系统代理的 ws 探测成功应直接判已验证"
    assert calls == [None, "http://127.0.0.1:20890"], calls
    assert not http.called
    assert endpoint.external_verified is False
    print("PASS  直连 ws 失败后经系统代理的 ws 探测可完成验证")


def test_external_verify_success_after_hard_fail():
    """连续 DNS 硬失败（旧逻辑直接放弃）之前必须先尝试外部验证。"""
    manager = _manager()
    endpoint = tunnel.PublicEndpoint("blocked.example.test", 443, "cloudflared")
    seen = {}

    def fake_urlopen(req, timeout=None, **kwargs):
        seen["url"] = getattr(req, "full_url", req)
        seen["timeout"] = timeout
        return FakeJsonResponse(json.dumps(
            {"contents": "<html>PotSync relay server</html>"}))

    with patch.object(tunnel, "_ws_probe_bounded",
                      return_value=(False, "getaddrinfo failed")), \
            patch.object(tunnel.TunnelManager, "_open_public_url",
                         side_effect=OSError("getaddrinfo failed")), \
            patch.object(tunnel, "system_proxy_url", return_value=""), \
            patch.object(tunnel, "EXTERNAL_VERIFY_ENABLED", True), \
            patch.object(tunnel.urllib.request, "urlopen", fake_urlopen), \
            patch.object(manager._stopped, "wait", return_value=False):
        ok = manager._verify_endpoint(endpoint, timeout=10)
    assert ok is True, "外部验证成功应返回 True，而不是被早期硬失败提前放弃"
    assert endpoint.external_verified is True and endpoint.unverified is False
    target_q = tunnel.urllib.parse.quote(
        "https://blocked.example.test/", safe="")
    assert seen["url"] == tunnel.EXTERNAL_VERIFY_URL.format(q=target_q), seen
    assert 1.0 <= seen["timeout"] <= 8.0, seen["timeout"]
    print("PASS  本机 DNS 硬失败时外部验证成功 → 标记 external_verified")


def test_external_verify_failure_keeps_soft_fallback():
    manager = _manager()
    endpoint = tunnel.PublicEndpoint("blocked.example.test", 443, "cloudflared")
    statuses = []
    calls = []

    def fake_urlopen(req, timeout=None, **kwargs):
        calls.append(req)
        return FakeJsonResponse(json.dumps(
            {"contents": "<html>not potsync</html>"}))

    with patch.object(tunnel, "_ws_probe_bounded",
                      return_value=(False, "getaddrinfo failed")), \
            patch.object(tunnel.TunnelManager, "_open_public_url",
                         side_effect=OSError("getaddrinfo failed")), \
            patch.object(tunnel, "system_proxy_url", return_value=""), \
            patch.object(tunnel, "EXTERNAL_VERIFY_ENABLED", True), \
            patch.object(tunnel.urllib.request, "urlopen", fake_urlopen), \
            patch.object(manager._stopped, "wait", return_value=False):
        manager._on_status = statuses.append
        ok = manager._verify_endpoint(endpoint, timeout=10)
    assert ok is False
    assert endpoint.external_verified is False and endpoint.unverified is False
    assert "域名无法解析" in manager._verification_error
    assert len(calls) == 1, "外部验证失败后不应在硬失败路径反复重试"
    print("PASS  外部验证失败保持旧行为：返回 False + 原错误，交给未自测兜底")


def test_external_verify_times_out_within_budget():
    """本机只是超时（无硬失败词）时，截止前也要让出 8 秒尝试外部验证。"""
    manager = _manager()
    endpoint = tunnel.PublicEndpoint("slow.example.test", 443, "cloudflared")
    seen = {}

    def fake_urlopen(req, timeout=None, **kwargs):
        seen["timeout"] = timeout
        return FakeJsonResponse(json.dumps(
            {"contents": "PotSync relay server"}))

    started = time.monotonic()
    with patch.object(tunnel, "_ws_probe_bounded",
                      return_value=(False, "timed out")), \
            patch.object(tunnel.TunnelManager, "_open_public_url",
                         side_effect=OSError("timed out")), \
            patch.object(tunnel, "system_proxy_url", return_value=""), \
            patch.object(tunnel, "EXTERNAL_VERIFY_ENABLED", True), \
            patch.object(tunnel.urllib.request, "urlopen", fake_urlopen):
        ok = manager._verify_endpoint(endpoint, timeout=2.0)
    elapsed = time.monotonic() - started
    assert ok is True and endpoint.external_verified is True
    assert elapsed < 1.5, f"外部验证应在预算内提前进行，实际耗时 {elapsed:.2f}s"
    print("PASS  本机超时场景在预算内触发外部验证并成功")


def test_external_verify_ignores_non_https():
    endpoint = tunnel.PublicEndpoint("bore.pub", 41001, "bore")
    with patch.object(tunnel, "EXTERNAL_VERIFY_ENABLED", True), \
            patch.object(tunnel.urllib.request, "urlopen") as urlopen:
        assert tunnel._external_verify(endpoint, timeout=0.1) is False
        assert not urlopen.called
    print("PASS  外部验证只用于 https 入口（纯 TCP bore 不走第三方抓取）")


def test_control_reachable_allows_proxy():
    provider = tunnel.TunnelProvider()
    provider.control = ("127.0.0.1", 1)
    with patch.object(tunnel, "PROXY_ENABLED", True), \
            patch.object(tunnel, "system_proxy_url",
                         return_value="http://127.0.0.1:20890"):
        assert tunnel.TunnelManager._control_reachable(provider, timeout=0.5) \
            == (True, "")
    with patch.object(tunnel, "PROXY_ENABLED", False), \
            patch.object(tunnel, "system_proxy_url",
                         return_value="http://127.0.0.1:20890"):
        ok, why = tunnel.TunnelManager._control_reachable(provider, timeout=0.5)
        assert ok is False and "连不上" in why
    print("PASS  控制端口直连失败但系统代理开启时不提前跳过该方式")


# --------------------------------------------------------------------------- #
# D. ProxyBridge
# --------------------------------------------------------------------------- #
def test_proxy_bridge_roundtrip_with_auth():
    echo = TinyEchoServer()
    echo.start()
    record = {}
    proxy = TinyConnectProxy(record, fixed_target_port=echo.port)
    proxy.start()
    bridge = tunnel.ProxyBridge(
        "echo.test", 12345,
        f"http://user:p%40ss@127.0.0.1:{proxy.port}")
    port = bridge.start()
    try:
        assert port > 0 and port != proxy.port
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.settimeout(5)
            c.sendall(b"hello bridge")
            assert c.recv(64) == b"hello bridge"
            c.sendall(b"second message")
            assert c.recv(64) == b"second message"
        head = record.get("head", [])
        assert head and head[0] == "CONNECT echo.test:12345 HTTP/1.1", head
        assert "Host: echo.test:12345" in head
        expected = "Proxy-Authorization: Basic " + base64.b64encode(
            b"user:p@ss").decode("ascii")
        assert expected in head, head
        # 同一个桥可服务多条连接
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.settimeout(5)
            c.sendall(b"again")
            assert c.recv(16) == b"again"
    finally:
        bridge.stop()
        proxy.stop()
        echo.stop()
    assert _port_closed(port), "ProxyBridge.stop() 后监听端口仍在"
    print("PASS  ProxyBridge 经 CONNECT 代理双向转发（含 Basic 鉴权、多连接）")


def test_proxy_bridge_no_proxy_and_reject():
    empty = tunnel.ProxyBridge("echo.test", 1, "")
    assert empty.start() == 0
    empty.stop()                       # 无代理时 stop 也必须安全

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv_port = srv.getsockname()[1]

    def reject_once():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        try:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        except OSError:
            pass
        finally:
            conn.close()

    threading.Thread(target=reject_once, daemon=True).start()
    bridge = tunnel.ProxyBridge("echo.test", 1, f"http://127.0.0.1:{srv_port}")
    port = bridge.start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.settimeout(5)
            assert c.recv(16) == b"", "代理拒绝 CONNECT 时应直接关闭连接"
    finally:
        bridge.stop()
        srv.close()
    print("PASS  无代理时 ProxyBridge 安全空转；CONNECT 非 200 时关闭连接")


# --------------------------------------------------------------------------- #
# E. command() 与 _run_provider 的代理桥接线
# --------------------------------------------------------------------------- #
def test_provider_commands_with_bridge_port():
    bore = tunnel.BoreProvider()
    exe = Path("bore.exe")
    plain = bore.command(exe, 8765)
    assert plain == [str(exe), "local", "8765", "--to", "bore.pub"], plain
    bridged = bore.command(exe, 8765, bridge_port=45678)
    assert bridged == [str(exe), "local", "8765",
                       "--to", "127.0.0.1:45678"], bridged

    pinggy = tunnel.PinggyProvider()
    p_plain = pinggy.command(Path("ssh.exe"), 8765)
    p_bridged = pinggy.command(Path("ssh.exe"), 8765, bridge_port=45679)
    assert p_plain[p_plain.index("-p") + 1] == "443"
    assert p_bridged[p_bridged.index("-p") + 1] == "45679"
    assert "HostName=127.0.0.1" in p_bridged
    assert "HostKeyAlias=a.pinggy.io" in p_bridged
    assert "HostName=127.0.0.1" not in p_plain
    assert p_plain[-1] == "a.pinggy.io" and p_bridged[-1] == "a.pinggy.io"
    for opt in ("StrictHostKeyChecking=no", "LogLevel=ERROR",
                "UserKnownHostsFile=NUL", "BatchMode=yes",
                "ServerAliveInterval=20", "ServerAliveCountMax=3"):
        assert opt in p_plain and opt in p_bridged, opt
    assert "-R" in p_plain and "-R" in p_bridged
    # 反向转发必须写 127.0.0.1：Windows ssh 会把 localhost 先解析成 ::1，
    # 而内嵌中继只监听 127.0.0.1 —— 写成 localhost 时隧道通了但请求到不了本地。
    r_plain = p_plain[p_plain.index("-R") + 1]
    r_bridged = p_bridged[p_bridged.index("-R") + 1]
    assert r_plain == "0:127.0.0.1:8765", r_plain
    assert r_bridged == "0:127.0.0.1:8765", r_bridged
    assert "localhost" not in r_plain and "localhost" not in r_bridged
    print("PASS  bore/pinggy 带桥端口时命令正确，无桥时保持原命令，-R 指 127.0.0.1")


class BridgeProvider(tunnel.TunnelProvider):
    name = "bridge-test"
    kind = "tcp"
    bridge_target = ("echo.test", 12345)

    def __init__(self):
        self.bridge_port = None

    def ensure_binary(self, status):
        return Path(sys.executable)

    def command(self, exe, local_port, bridge_port=None):
        self.bridge_port = bridge_port
        code = ("import time; print('listening at bore.pub:41001', flush=True); "
                "time.sleep(30)")
        return [str(exe), "-c", code]

    def parse_line(self, line):
        return tunnel.BoreProvider().parse_line(line)


def test_run_provider_uses_proxy_bridge_and_env():
    echo = TinyEchoServer()
    echo.start()
    record = {}
    proxy = TinyConnectProxy(record, fixed_target_port=echo.port)
    proxy.start()
    proxy_url = f"http://127.0.0.1:{proxy.port}"
    manager = _manager()
    provider = BridgeProvider()
    spawned = {}
    real_popen = subprocess.Popen

    def spawn(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        spawned["proc"] = child
        spawned["env"] = kwargs.get("env")
        return child

    try:
        with patch.object(tunnel, "PROXY_ENABLED", True), \
                patch.object(tunnel, "system_proxy_url",
                             return_value=proxy_url), \
                patch("tunnel.subprocess.Popen", side_effect=spawn):
            endpoint = manager._run_provider(provider, 8765, startup_budget=5)
        assert endpoint is not None and endpoint.host == "bore.pub" \
            and endpoint.port == 41001
        assert provider.bridge_port and provider.bridge_port != proxy.port
        assert len(manager._bridges) == 1
        bridge = manager._bridges[0]
        assert bridge.provider_name == "bridge-test"
        assert bridge._port == provider.bridge_port
        env = spawned["env"] or {}
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                    "http_proxy", "https_proxy", "all_proxy"):
            assert env.get(key) == proxy_url, (key, env.get(key))
        for key in ("NO_PROXY", "no_proxy"):
            parts = [p.strip() for p in env.get(key, "").split(",")]
            for host in ("localhost", "127.0.0.1", "::1"):
                assert host in parts, (key, parts)
        # 桥真的能经 fake proxy 转发到本地回声服务
        with socket.create_connection(
                ("127.0.0.1", provider.bridge_port), timeout=5) as c:
            c.settimeout(5)
            c.sendall(b"proxied")
            assert c.recv(16) == b"proxied"
        assert record["head"][0] == "CONNECT echo.test:12345 HTTP/1.1"
        # 输掉竞速后的清理必须把桥一起停掉
        manager._cleanup_losers("some-other-winner")
        assert manager._bridges == []
        assert _port_closed(provider.bridge_port), "竞速失败后 ProxyBridge 仍在监听"
        assert spawned["proc"].poll() is not None
    finally:
        manager.stop()
        proxy.stop()
        echo.stop()
    print("PASS  _run_provider：代理环境变量 + 经 ProxyBridge 启动，失败清理停桥")


def test_run_provider_without_proxy_is_unchanged():
    manager = _manager()
    provider = BridgeProvider()
    spawned = {}
    real_popen = subprocess.Popen

    def spawn(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        spawned["proc"] = child
        spawned["env"] = kwargs.get("env")
        return child

    try:
        with patch.object(tunnel, "PROXY_ENABLED", True), \
                patch.object(tunnel, "system_proxy_url", return_value=""), \
                patch("tunnel.subprocess.Popen", side_effect=spawn):
            endpoint = manager._run_provider(provider, 8765, startup_budget=5)
        assert endpoint is not None and endpoint.host == "bore.pub"
        assert provider.bridge_port is None
        assert spawned["env"] is None, "无代理时不改变子进程环境"
        assert manager._bridges == []
    finally:
        manager.stop()
    print("PASS  无系统代理时不建桥、不改 env（保持原行为）")


def test_defaults_and_flags():
    ep = tunnel.PublicEndpoint("a.trycloudflare.com", 443, "cloudflared")
    assert ep.external_verified is False and ep.unverified is False
    ep2 = tunnel.PublicEndpoint("bore.pub", 1, "bore")
    assert ep2.kind == "tcp"
    assert tunnel.PROXY_ENABLED is True
    assert tunnel.EXTERNAL_VERIFY_ENABLED is True
    assert "{q}" in tunnel.EXTERNAL_VERIFY_URL
    assert tunnel.RACE_VERIFY_S == 22.0 and tunnel.RACE_TOTAL_S == 42.0
    print("PASS  默认开关、PublicEndpoint.external_verified、竞速预算常量")


def main() -> int:
    test_system_proxy_url_choices()
    test_with_proxy_env()
    test_ws_probe_passes_proxy_arg()
    test_verify_endpoint_uses_proxy_ws_probe()
    test_external_verify_success_after_hard_fail()
    test_external_verify_failure_keeps_soft_fallback()
    test_external_verify_times_out_within_budget()
    test_external_verify_ignores_non_https()
    test_control_reachable_allows_proxy()
    test_proxy_bridge_roundtrip_with_auth()
    test_proxy_bridge_no_proxy_and_reject()
    test_provider_commands_with_bridge_port()
    test_run_provider_uses_proxy_bridge_and_env()
    test_run_provider_without_proxy_is_unchanged()
    test_defaults_and_flags()
    print("\n全部通过 ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
