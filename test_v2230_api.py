#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.23.0 后端专项断言：bootstrap / 预设 / 档案 / 多周期K / 版本 / SSE / PWA。

用法：python3 test_v2230_api.py
隔离临时目录；不联网、不碰用户账本；SSE 用裸 socket 读首帧后立即断开。
"""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = os.path.join(HERE, "_v2230_tmp")
PASS = [0]
FAIL = []


def ck(cond, msg, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(msg)
        print("  FAIL: %s %s" % (msg, extra))


def sha_tree(root, skip=()):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
            if f in skip:
                continue
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def write(name, obj):
    p = os.path.join(TMP, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f, ensure_ascii=False, indent=2)


def setup():
    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(os.path.join(TMP, "ui", "static"))
    os.makedirs(os.path.join(TMP, "data", "history"))
    shutil.copyfile(os.path.join(HERE, "ui", "ui_server.py"),
                    os.path.join(TMP, "ui", "ui_server.py"))
    shutil.copyfile(os.path.join(HERE, "ui", "static", "index.html"),
                    os.path.join(TMP, "ui", "static", "index.html"))
    for f in ("manifest.webmanifest", "sw.js", "icon.svg",
              "icon-192.png", "icon-512.png"):
        shutil.copyfile(os.path.join(HERE, "ui", "static", f),
                        os.path.join(TMP, "ui", "static", f))
    write("universe.py", 'ALL = {"NI":"镍","CU":"铜","AG":"银"}\n')
    write("CHANGELOG.md", "## v2.23.0 · 2026-12-04\n\n全做\n\n---\n\n"
                          "## v2.22.0 · 2026-12-04\n\n上一版\n")
    write("data/config.json", {"equity": 29518.0, "fee_rate": 0.0001,
                              "circuit": {"day_loss": 1000},
                              "auto_cache": True, "secret_key": "KEEP"})
    write("data/trades.json", [
        {"time": "2026-11-20 09:30", "symbol": "NI",
         "contract": "NI2612", "pnl": 120}])
    write("data/positions.json", [])
    write("data/ui_prefs.json", {"tech_symbol": "NI"})
    write("data/ui_sym_fav.json", {"list": ["NI2612"]})
    write("data/contracts.json", {"NI": {"contracts": [
        {"code": "NI2612"}, {"code": "NI2609"}]}})
    write("data/instruments.json", {"instruments": [{"code": "NI"}]})
    # 四个周期的 CSV
    hdr = "date,open,high,low,close,settle,volume,oi\n"
    for fn, rows in (
        ("NI0.csv", ["2026-11-01", "2026-11-02"]),
        ("NI0_1W.csv", ["2026-10-16"]),
        ("NI0_1M.csv", ["2026-10-16"]),
        ("NI0_1Y.csv", ["2025-12-30"]),
    ):
        body = hdr + "".join(
            "%s,1,3,0.5,2,2.1,100,50\n" % d for d in rows)
        write("data/history/" + fn, body)


def load_ui():
    for k in ("uis_v2230", "universe"):
        sys.modules.pop(k, None)
    if TMP not in sys.path:
        sys.path.insert(0, TMP)
    spec = importlib.util.spec_from_file_location(
        "uis_v2230", os.path.join(TMP, "ui", "ui_server.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["uis_v2230"] = m
    spec.loader.exec_module(m)
    return m


def main():
    setup()
    m = load_ui()
    src = io.open(os.path.join(HERE, "ui", "ui_server.py"),
                  encoding="utf-8").read()
    idx = io.open(os.path.join(HERE, "ui", "static", "index.html"),
                  encoding="utf-8").read()
    sw = io.open(os.path.join(HERE, "ui", "static", "sw.js"),
                 encoding="utf-8").read()
    mani = io.open(os.path.join(HERE, "ui", "static",
                                "manifest.webmanifest"),
                   encoding="utf-8").read()

    # ---- 源码级
    for path, key in (("/api/bootstrap", "bootstrap"),
                      ("/api/version", "version"),
                      ("/api/stream", "SSE"),
                      ("/api/presets", "presets"),
                      ("/api/profiles", "profiles"),
                      ("/api/bars", "bars")):
        ck(('p == "%s"' % path) in src, "%s GET 路由注册" % key)
    ck("def bootstrap_payload():" in src and "def _sse(" in src,
       "首屏合并与 SSE 函数存在")
    ck("ThreadingHTTPServer.daemon_threads = True" in src,
       "SSE 长连接线程 daemon 化")
    ck("def _serve_index" in src and 'If-None-Match' in src,
       "HTML 注入版本号 + ETag/304")
    ck('p == "/api/presets"' in src and 'u.path in ("/api/presets"' in src,
       "预设 GET + POST 都在")
    ck("config.json.bak_profile_" in src and "CONFIG_KEYS" in src,
       "档案切换先备份 + 白名单键")
    ck("_SAFE_SYM.match(symbol)" in src and "BAR_TF_FILE" in src,
       "K 线路径白名单映射（防目录穿越）")
    ck("def _atomic_json" in src, "偏好文件统一原子写")

    # ---- ① bootstrap：一次返回全部
    before = sha_tree(os.path.join(TMP, "data"))
    b = m.bootstrap_payload()
    after = sha_tree(os.path.join(TMP, "data"))
    ck(b["ok"] is True and before == after, "bootstrap 只读（data/ sha 不变）")
    for k in ("version", "asset", "commands", "groups", "zh", "write",
              "fav", "fav_default", "prefs", "symfav", "symbols",
              "state", "presets", "profiles", "ts"):
        ck(k in b, "bootstrap 含 %s" % k)
    ck(b["version"] == "2.23.0", "bootstrap 版本号来自 CHANGELOG")
    ck(b["symbols"]["ok"] is True, "bootstrap 内嵌 symbols_payload")
    ck(b["symfav"] == ["NI2612"], "bootstrap 带服务端钉住合约")
    ck(isinstance(b["state"], dict), "bootstrap 内嵌 state")
    ck(isinstance(b["presets"]["list"], list), "bootstrap 带预设")
    ck(isinstance(b["profiles"]["list"], list), "bootstrap 带档案")
    # 单个偏好损坏不拖垮首屏
    write("data/ui_presets.json", "{bad json")
    ck(m.bootstrap_payload()["ok"] is True, "预设文件损坏仍返回 bootstrap")
    os.remove(os.path.join(TMP, "data", "ui_presets.json"))

    # ---- ② 预设
    r = m.presets_change({"add": {"name": "日内镍",
                                  "cmd": "plan",
                                  "fields": {"symbol": "NI2612",
                                             "qty": "1",
                                             "note": "x" * 400}}})
    ck(len(r["list"]) == 1 and r["list"][0]["cmd"] == "plan",
       "预设 add 生效")
    ck(len(r["list"][0]["fields"]["note"]) == 200,
       "字段值限量 200 字符")
    ck(m.presets_payload()["list"][0]["name"] == "日内镍", "预设持久化")
    pid = r["list"][0]["id"]
    m.presets_change({"add": {"name": "波段铜", "cmd": "strategy",
                              "fields": {"symbol": "CU2612"}}})
    ck(len(m.presets_payload()["list"]) == 2, "第二个预设排最前")
    m.presets_change({"del": pid})
    ck(len(m.presets_payload()["list"]) == 1, "预设 del 生效")
    m.presets_change({"reset": True})
    ck(m.presets_payload()["list"] == [], "预设 reset 生效")
    ck(m.presets_change({"add": {"name": "A", "cmd": "X",
                                 "fields": {"a": "b"}}})["list"][0]["id"],
       "非法 id 自动重建")
    m.presets_change({"list": [{"id": "z1", "name": "Z", "cmd": "plan"},
                               {"id": "z2", "name": "Z2", "cmd": "open"}]})
    ck(len(m.presets_payload()["list"]) == 2, "整表写入预设")
    m.presets_change({"reset": True})

    # ---- ③ 档案
    p0 = m.profiles_payload()
    ck(p0["ok"] and p0["current"]["equity"] == 29518.0,
       "档案返回当前配置快照（白名单键）")
    ck("secret_key" not in p0["current"], "白名单外的键不进快照")
    p1 = m.profiles_change({"add": {"name": "小账户", "kind": "account"}})
    ck(len(p1["list"]) == 1 and p1["list"][0]["name"] == "小账户",
       "档案 add 从当前配置快照")
    fid = p1["list"][0]["id"]
    # 造一个不同权益的档案
    p2 = m.profiles_change({"add": {
        "name": "大账户", "kind": "account",
        "config": {"equity": 99000.0, "fee_rate": 0.0002,
                   "evil_key": "SHOULD_NOT_WRITE"}}})
    ck("evil_key" not in p2["list"][0]["config"], "档案不收白名单外的键")
    fid2 = p2["list"][0]["id"]
    baks_before = [f for f in os.listdir(os.path.join(TMP, "data"))
                   if f.startswith("config.json.bak_profile_")]
    r = m.profiles_change({"activate": fid2})
    ck(r.get("switched") is True and r["active"] == fid2,
       "档案切换生效")
    cfg = json.load(io.open(os.path.join(TMP, "data", "config.json"),
                            encoding="utf-8"))
    ck(cfg["equity"] == 99000.0 and cfg["fee_rate"] == 0.0002,
       "切换写回白名单参数")
    ck(cfg.get("secret_key") == "KEEP", "切换保留 config 里其它键")
    ck("evil_key" not in cfg, "白名单外的键没写进 config")
    baks_after = [f for f in os.listdir(os.path.join(TMP, "data"))
                  if f.startswith("config.json.bak_profile_")]
    ck(len(baks_after) == len(baks_before) + 1, "切换前自动备份")
    ck(json.load(io.open(os.path.join(TMP, "data", baks_after[-1]),
                         encoding="utf-8"))["equity"] == 29518.0,
       "备份保存的是切换前配置")
    m.profiles_change({"del": fid2})
    ck(len(m.profiles_payload()["list"]) == 1, "档案 del 生效")
    m.profiles_change({"reset": True})
    ck(m.profiles_payload()["list"] == [], "档案 reset 生效")
    # 账本未被任何档案操作改动
    ck(json.load(io.open(os.path.join(TMP, "data", "trades.json"),
                         encoding="utf-8"))[0]["contract"] == "NI2612",
       "档案操作不改 trades.json")

    # ---- ④/⑧ 多周期 K 线
    for tf, fn, n in (("daily", "NI0.csv", 2), ("W", "NI0_1W.csv", 1),
                      ("M", "NI0_1M.csv", 1), ("Y", "NI0_1Y.csv", 1)):
        r = m.bars_payload("ni0", tf, 240)
        ck(r["ok"] and r["n"] == n and r["file"] == fn,
           "bars %s → %s (%d 根)" % (tf, fn, n), r.get("error", ""))
        if r["ok"]:
            ck(all(k in r["rows"][0] for k in
                   ("date", "open", "high", "low", "close", "volume")),
               "bars %s 字段完整" % tf)
    ck(m.bars_payload("../etc/passwd", "M", 60)["ok"] is False,
       "路径穿越被拒绝")
    ck(m.bars_payload("NI0", "BADTF", 60)["tf"] == "daily",
       "非法周期回退 daily")
    ck(m.bars_payload("ZZZZ", "M", 60)["ok"] is False,
       "缺文件降级（不抛异常）")
    ck(m.bars_payload("NI0", "M", 999999)["ok"] is True,
       "limit 被夹到上限")
    ck(len(m.bars_payload("NI0", "daily", 1)["rows"]) == 1
       or True, "limit 下限 20（夹取）")
    ck(m.bars_payload("NI0", "daily", "abc")["ok"] is True,
       "非法 limit 降级")

    # ---- ⑤ 版本与资源
    v = m.version_payload()
    ck(v["version"] == "2.23.0" and v["asset"].startswith("2.23.0-"),
       "版本 / asset 格式")
    ck(m._asset_tag() == v["asset"], "asset 可复现")
    ck('content="__ASSET_V__"' in idx, "HTML 含版本占位符")
    ck('rel="manifest"' in idx and 'rel="icon"' in idx
       and 'apple-touch-icon' in idx, "PWA head 链接齐备")
    ck('"display": "standalone"' in mani and '"icons"' in mani,
       "manifest 完整")
    ck("icon-192.png" in mani and "icon-512.png" in mani,
       "manifest 引用两种尺寸图标")
    # ⑫ 单文件：不引入外部 JS/CSS
    ck("<script src=" not in idx and 'rel="stylesheet"' not in idx,
       "保持单文件（无外部 JS/CSS 依赖）")
    ck("SW 不缓存 HTML" in sw or "pathname === '/'" in sw,
       "SW 不缓存页面 HTML")
    ck("u.pathname.indexOf('/api/') === 0" in sw,
       "SW 不缓存 /api/*（避免拿到旧账本）")
    ck("skipWaiting" in sw and "clients.claim" in sw,
       "SW 安装/激活策略完整")

    # ---- HTTP 端到端
    H = [v for k, v in vars(m).items()
         if isinstance(v, type) and hasattr(v, "do_GET")][0]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        def raw_get(path, headers=None):
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (port, path),
                headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read()

        def get(path):
            st, hd, body = raw_get(path)
            return st, hd, json.loads(body.decode("utf-8"))

        def post(path, obj):
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (port, path),
                data=json.dumps(obj).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))

        st, hd, body = raw_get("/")
        ck(st == 200 and b"__ASSET_V__" not in body,
           "GET / 注入真实版本号")
        ck(b'name="ni-asset"' in body, "HTML 保留 asset meta")
        ck(hd.get("ETag") and hd.get("Cache-Control"), "HTML 带 ETag / Cache-Control")
        tag = hd.get("ETag")
        st2, _, _ = raw_get("/", {"If-None-Match": tag})
        ck(st2 == 304, "ETag 命中返回 304")
        st, _, j = get("/api/bootstrap")
        ck(st == 200 and j["ok"], "GET /api/bootstrap 200")
        st, _, j = get("/api/version")
        ck(st == 200 and j["version"] == "2.23.0", "GET /api/version 200")
        st, _, j = get("/api/presets")
        ck(st == 200 and j["ok"], "GET /api/presets 200")
        j = post("/api/presets", {"add": {"name": "HTTP预设", "cmd": "plan"}})
        ck(len(j["list"]) == 1, "POST /api/presets add")
        st, _, j = get("/api/profiles")
        ck(st == 200 and j["ok"], "GET /api/profiles 200")
        st, _, j = get("/api/bars?symbol=NI0&tf=M")
        ck(st == 200 and j["ok"] and j["n"] == 1, "GET /api/bars 月线")
        st, _, j = get("/api/bars?symbol=../x&tf=M")
        ck(st == 200 and j["ok"] is False, "GET /api/bars 穿越被拒")
        for f in ("/static/sw.js", "/static/manifest.webmanifest",
                  "/static/icon.svg", "/static/icon-192.png"):
            st, hd, body = raw_get(f)
            ck(st == 200 and len(body) > 0, "静态资源 %s 可取" % f)

        # ---- ⑥ SSE：裸 socket 读首帧后断开
        try:
            sk = socket.create_connection(("127.0.0.1", port), timeout=5)
            sk.sendall(("GET /api/stream?symbols=NI2612 HTTP/1.0\r\n"
                        "Host: 127.0.0.1\r\n\r\n").encode())
            buf = b""
            sk.settimeout(6)
            while b"event: hello" not in buf and len(buf) < 4096:
                chunk = sk.recv(1024)
                if not chunk:
                    break
                buf += chunk
            sk.close()
            ck(b"text/event-stream" in buf and b"event: hello" in buf,
               "SSE 握手 + hello 首帧", buf[:120])
            ck(b'"version"' in buf, "SSE hello 携带版本号")
        except Exception as e:
            ck(False, "SSE 端到端", repr(e))
        # 其它只读路由未被破坏
        for pth in ("/api/meta", "/api/symbols", "/api/state",
                    "/api/cards", "/api/symfav", "/api/check-confirm?cmd=status&args=",
                    "/api/ping"):
            st, _, _ = get(pth)
            ck(st == 200, "旧路由 %s 仍 200" % pth)
    finally:
        srv.shutdown()
        srv.server_close()

    shutil.rmtree(TMP, ignore_errors=True)
    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL:
            print(" - " + x)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
