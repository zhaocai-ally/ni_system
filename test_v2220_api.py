#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.22.0 后端专项断言：常用合约同步 / 统一确认 / 动态版本号。

用法：python3 test_v2220_api.py
隔离临时目录，不联网、不碰用户数据、不写交易文件。
"""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = os.path.join(HERE, "_v2220_tmp")
PASS = [0]
FAIL = []


def ck(cond, msg, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(msg)
        print("  FAIL: %s %s" % (msg, extra))


def sha_tree(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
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
    os.makedirs(os.path.join(TMP, "ui"))
    os.makedirs(os.path.join(TMP, "data"))
    shutil.copyfile(os.path.join(HERE, "ui", "ui_server.py"),
                    os.path.join(TMP, "ui", "ui_server.py"))
    write("universe.py", 'ALL = {"NI":"镍","CU":"铜","AG":"银"}\n')
    write("data/trades.json", [
        {"time": "2026-11-20 09:30", "symbol": "NI", "contract": "NI2612"}])
    write("data/positions.json", [])
    write("data/ui_prefs.json", {"tech_symbol": "NI"})
    write("CHANGELOG.md", "## v2.22.0 · 2026-12-04\n\n新功能\n\n---\n\n"
                          "## v2.21.1 · 2026-12-02\n\n旧功能\n")


def load_ui():
    for k in ("uis_v2220", "universe"):
        sys.modules.pop(k, None)
    if TMP not in sys.path:
        sys.path.insert(0, TMP)
    spec = importlib.util.spec_from_file_location(
        "uis_v2220", os.path.join(TMP, "ui", "ui_server.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["uis_v2220"] = m
    spec.loader.exec_module(m)
    return m


def main():
    setup()
    m = load_ui()
    src = io.open(os.path.join(HERE, "ui", "ui_server.py"),
                  encoding="utf-8").read()
    idx = io.open(os.path.join(HERE, "ui", "static", "index.html"),
                  encoding="utf-8").read()

    # ---- 源码级：接口与职责
    ck('p == "/api/symfav"' in src, "GET /api/symfav 已注册")
    ck('u.path == "/api/symfav"' in src, "POST /api/symfav 已注册")
    ck('p == "/api/check-confirm"' in src, "GET /api/check-confirm 已注册")
    ck("def load_symfav():" in src and "def save_symfav(lst):" in src
       and "def symfav_change(" in src, "常用合约读写函数齐备")
    ck("def check_confirm_payload(" in src, "统一确认判定函数存在")
    ck("def current_version():" in src, "动态版本号函数存在")
    ck('"version": current_version()' in src, "/api/meta 返回 version")
    ck('"symfav": load_symfav()' in src, "/api/meta 返回 symfav")
    ck("os.replace(tmp, SYMFAV_PATH)" in src, "常用合约原子写")
    ck("needs_confirm(cmd, args)" in src and "with_ui_args(cmd, args)" in src,
       "确认判定复用后端唯一清单与最终参数")
    ck('"pinned": pinned' in src, "/api/symbols 返回 pinned")
    ck("v1019" not in idx, "前端版本号不再写死")
    ck(">v1019<" not in idx, "前端 HTML 无旧版本字面量")
    ck('id="uiVer"' in idx, "版本号元素有 id 供动态写入")
    # 单次确认：runForm 不再自己 confirm；exec 兜底带 !confirmed
    rf = idx[idx.find("async function runForm(c):")
             if idx.find("async function runForm(c):") > 0
             else idx.find("async function runForm(c){"):
         idx.find("async function run(cmd, args)")]
    ck("confirm(" not in rf, "runForm 不再弹确认（统一交给 exec）")
    ck("if(r.need_confirm && !confirmed)" in idx,
       "exec 兜底确认带 !confirmed，绝不出现第二次弹窗")
    ck("/api/check-confirm" in idx, "前端调用统一确认接口")

    # ---- 归一与增删改
    ck(m._sym_clean(" ni2612 ") == "NI2612", "_sym_clean 去空格 + 大写")
    ck(m._sym_clean("NI2612，SS2612") == "NI2612,SS2612",
       "_sym_clean 中文逗号归一")
    ck(m._sym_clean(" ni2612 , , ss2612 ") == "NI2612,SS2612",
       "_sym_clean 去空段")
    ck(m._sym_clean("") == "", "_sym_clean 空值安全")

    before = sha_tree(os.path.join(TMP, "data"))
    got = m.symfav_change(add="ni2612")
    ck(got == ["NI2612"], "add 后归一并返回", got)
    ck(m.load_symfav() == ["NI2612"], "add 持久化")
    m.symfav_change(add="SS2612")
    ck(m.load_symfav() == ["SS2612", "NI2612"], "新钉住的排最前")
    m.symfav_change(add="SS2612")
    ck(m.load_symfav() == ["SS2612", "NI2612"], "重复 add 去重且不改顺序")
    m.symfav_change(delete="NI2612")
    ck(m.load_symfav() == ["SS2612"], "del 生效")
    m.symfav_change(reset=True)
    ck(m.load_symfav() == [], "reset 清空")
    m.symfav_change(whole=["CU2612", "AG2612"])
    ck(m.load_symfav() == ["CU2612", "AG2612"], "whole 整表写入")
    ck(m._sym_clean("../etc/passwd") == "../ETC/PASSWD", "脏串被清洗")
    ck(not m._SYMFAV_RE.match(m._sym_clean("../etc/passwd")),
       "非法路径串被拒绝")
    ck(not m._SYMFAV_RE.match(m._sym_clean("NI2612;rm -rf")),
       "含分号命令串被拒绝")

    # 上限与 tmp 残留
    m.symfav_change(whole=["T%04d" % i for i in range(30)])
    ck(len(m.load_symfav()) == m.SYMFAV_MAX, "钉住数量上限 %d" % m.SYMFAV_MAX,
       len(m.load_symfav()))
    ck(not [f for f in os.listdir(os.path.join(TMP, "data"))
            if f.endswith(".tmp")], "原子写无 .tmp 残留")
    # 文件损坏 / 类型错误降级
    with io.open(m.SYMFAV_PATH, "w", encoding="utf-8") as f:
        f.write("{ broken json")
    ck(m.load_symfav() == [], "损坏 JSON 降级为空列表")
    write("data/ui_sym_fav.json", {"list": "not a list"})
    ck(m.load_symfav() == [], "list 字段类型错误降级")
    os.remove(m.SYMFAV_PATH)
    ck(m.load_symfav() == [], "文件缺失降级")

    # 只读：交易数据逐文件 sha 不变
    after = sha_tree(os.path.join(TMP, "data"))
    t1 = after.get("trades.json"), before.get("trades.json")
    p1 = after.get("positions.json"), before.get("positions.json")
    ck(t1[0] == t1[1], "常用合约操作不改 trades.json")
    ck(p1[0] == p1[1], "常用合约操作不改 positions.json")

    # ---- 统一确认
    r0 = m.check_confirm_payload("status", [])
    ck(r0["ok"] and r0["need_confirm"] is False,
       "只读命令无需确认")
    ck(r0["args"] == [], "只读命令参数原样返回")
    r1 = m.check_confirm_payload("open", ["--symbol", "NI2612"])
    ck(r1["need_confirm"] is True, "open 需要确认")
    ck(r1["args"] == ["--symbol", "NI2612"], "确认返回最终参数", r1["args"])
    ck(r1["given"] == ["--symbol", "NI2612"], "given 保留原始参数")
    r2 = m.check_confirm_payload("tech", ["--set-symbol", "CU"])
    ck(r2["need_confirm"] is True, "tech --set-symbol 需要确认")
    ck("--chart" in r2["args"],
       "确认框显示 with_ui_args 后的【真实】执行参数", r2["args"])
    ck(r2["args"] != r2["given"], "确认参数与原始参数确实不同（不是摆设）")
    r_rd = m.check_confirm_payload("tech", [])
    ck(r_rd["need_confirm"] is False and "--chart" in r_rd["args"],
       "只读命令也返回后端最终参数（结果条所见即所跑）", r_rd["args"])
    r3 = m.check_confirm_payload("fill", ["--yes"])
    ck(r3["need_confirm"] is True, "fill --yes 需要确认")
    r4 = m.check_confirm_payload("unknown_cmd_xyz", [])
    ck(r4["ok"] is True and r4["need_confirm"] is False,
       "未知命令不抛异常（由白名单在执行阶段拦）")
    r5 = m.check_confirm_payload("", [])
    ck(r5["ok"] is True, "空命令不抛异常")

    # ---- 动态版本号
    ck(m.current_version() == "2.22.0", "版本号读 CHANGELOG 首块",
       m.current_version())
    os.rename(os.path.join(TMP, "CHANGELOG.md"),
              os.path.join(TMP, "CHANGELOG.md.bak"))
    ck(m.current_version() == "", "CHANGELOG 缺失时返回空串不崩")
    os.rename(os.path.join(TMP, "CHANGELOG.md.bak"),
              os.path.join(TMP, "CHANGELOG.md"))

    # ---- /api/symbols 带 pinned
    m.symfav_change(whole=["NI2612"])
    sp = m.symbols_payload()
    ck(sp["ok"] and sp["pinned"] == ["NI2612"], "symbols_payload 返回 pinned")
    ck(sp["pinned_max"] == m.SYMFAV_MAX, "symbols_payload 返回上限")

    # ---- HTTP 端到端
    write("data/ui_sym_fav.json", {"list": ["CU2612"]})
    H = [v for k, v in vars(m).items()
         if isinstance(v, type) and hasattr(v, "do_GET")][0]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        def get(path):
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d%s" % (port, path), timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))

        def post(path, obj):
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (port, path),
                data=json.dumps(obj).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))

        j = get("/api/symfav")
        ck(j["ok"] and j["list"] == ["CU2612"] and j["max"] == 12,
           "GET /api/symfav 返回服务端列表")
        j = post("/api/symfav", {"add": " ag2612 "})
        ck(j["list"] == ["AG2612", "CU2612"], "POST add 生效且归一")
        ck(get("/api/symfav")["list"] == ["AG2612", "CU2612"],
           "POST 后 GET 读到同一份（多设备同步语义）")
        j = post("/api/symfav", {"del": "CU2612"})
        ck(j["list"] == ["AG2612"], "POST del 生效")
        j = post("/api/symfav", {"reset": True})
        ck(j["list"] == [], "POST reset 生效")
        j = get("/api/check-confirm?cmd=status&args=")
        ck(j["ok"] and j["need_confirm"] is False,
           "GET /api/check-confirm 只读命令")
        j = get("/api/check-confirm?cmd=tech&args=--set-symbol%20CU")
        ck(j["need_confirm"] is True and "--chart" in j["args"],
           "GET /api/check-confirm 返回最终参数")
        j = get("/api/meta")
        ck(j.get("version") == "2.22.0", "/api/meta 返回真实版本号")
        ck(j.get("symfav") == [], "/api/meta 返回 symfav")
        ck(get("/api/symbols")["ok"] is True, "/api/symbols 仍可用")
        for p in ("/api/state", "/api/cards", "/api/ping"):
            get(p)
        ck(True, "其它只读路由未被破坏")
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
