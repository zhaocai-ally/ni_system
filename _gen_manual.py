# -*- coding: utf-8 -*-
"""由 DAILY-MANUAL.md 生成自包含的 daily-manual.html（手机友好、深色）"""
import re, html, os

ROOT = "/data/workspace/ni_system"
MD = os.path.join(ROOT, "DAILY-MANUAL.md")
OUT = os.path.join(ROOT, "daily-manual.html")

md = open(MD, encoding="utf-8").read()

STYLE = """
*{box-sizing:border-box}
body{margin:0;padding:16px;background:#0d1117;color:#c9d1d9;
 font:15px/1.75 -apple-system,BlinkMacSystemFont,"Segoe UI","WenQuanYi Micro Hei",sans-serif;
 -webkit-text-size-adjust:100%}
.wrap{max-width:900px;margin:0 auto}
h1{font-size:24px;color:#58a6ff;border-bottom:2px solid #21262d;padding-bottom:10px;margin:8px 0 18px}
h2{font-size:19px;color:#e6edf3;margin:30px 0 12px;padding-left:10px;border-left:4px solid #58a6ff}
h3{font-size:16px;color:#adbac7;margin:20px 0 8px}
p{margin:10px 0}
code{background:#161b22;color:#79c0ff;padding:2px 6px;border-radius:4px;
 font:13px/1.5 ui-monospace,Consolas,Menlo,monospace;word-break:break-all}
pre{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:12px 14px;
 overflow-x:auto;margin:12px 0}
pre code{background:none;color:#a5d6ff;padding:0;font-size:13px;white-space:pre}
table{width:100%;border-collapse:collapse;margin:14px 0;font-size:14px;
 display:block;overflow-x:auto;white-space:nowrap}
th,td{border:1px solid #30363d;padding:8px 10px;text-align:left}
th{background:#161b22;color:#adbac7}
tr:nth-child(even) td{background:#11151c}
blockquote{margin:14px 0;padding:10px 14px;background:#161b22;
 border-left:4px solid #d29922;color:#adbac7;border-radius:0 6px 6px 0}
ul,ol{padding-left:24px;margin:10px 0}
li{margin:5px 0}
hr{border:0;border-top:1px solid #21262d;margin:26px 0}
.toc{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:14px 18px;margin:16px 0}
.toc a{color:#58a6ff;text-decoration:none;display:inline-block;margin:3px 0}
.toc a:hover{text-decoration:underline}
@media(max-width:600px){body{padding:10px;font-size:14px}h1{font-size:20px}h2{font-size:17px}}
"""


def inline(s):
    s = html.escape(s, quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    return s


lines = md.splitlines()
out = []
i = 0
para = []


def flush_para():
    if para:
        out.append("<p>%s</p>" % inline(" ".join(para)))
        para.clear()


while i < len(lines):
    ln = lines[i]
    st = ln.strip()

    if st.startswith("```"):
        flush_para()
        i += 1
        code = []
        while i < len(lines) and not lines[i].strip().startswith("```"):
            code.append(lines[i])
            i += 1
        i += 1
        out.append("<pre><code>%s</code></pre>" % html.escape("\n".join(code)))
        continue

    if st in ("---", "***", "___"):
        flush_para()
        out.append("<hr>")
        i += 1
        continue

    if st.startswith("#### "):
        flush_para()
        out.append("<h3>%s</h3>" % inline(st[5:]))
        i += 1
        continue
    if st.startswith("### "):
        flush_para()
        out.append("<h3>%s</h3>" % inline(st[4:]))
        i += 1
        continue
    if st.startswith("## "):
        flush_para()
        title = st[3:]
        out.append('<h2 id="s%d">%s</h2>' % (len(out), inline(title)))
        i += 1
        continue
    if st.startswith("# "):
        flush_para()
        out.append("<h1>%s</h1>" % inline(st[2:]))
        i += 1
        continue

    if st.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
        flush_para()
        head = [c.strip() for c in st.strip("|").split("|")]
        i += 2
        rows = []
        while i < len(lines) and lines[i].strip().startswith("|"):
            rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
            i += 1
        t = ["<table><thead><tr>"]
        t += ["<th>%s</th>" % inline(c) for c in head]
        t.append("</tr></thead><tbody>")
        for r in rows:
            t.append("<tr>" + "".join("<td>%s</td>" % inline(c) for c in r) + "</tr>")
        t.append("</tbody></table>")
        out.append("".join(t))
        continue

    if st.startswith(">"):
        flush_para()
        out.append("<blockquote>%s</blockquote>" % inline(st.lstrip("> ").strip()))
        i += 1
        continue

    if re.match(r"^[-*] ", st):
        flush_para()
        items = []
        while i < len(lines) and re.match(r"^[-*] ", lines[i].strip()):
            items.append("<li>%s</li>" % inline(lines[i].strip()[2:]))
            i += 1
        out.append("<ul>%s</ul>" % "".join(items))
        continue

    if re.match(r"^\d+\. ", st):
        flush_para()
        items = []
        while i < len(lines) and re.match(r"^\d+\. ", lines[i].strip()):
            items.append("<li>%s</li>" % inline(re.sub(r"^\d+\. ", "", lines[i].strip())))
            i += 1
        out.append("<ol>%s</ol>" % "".join(items))
        continue

    if not st:
        flush_para()
        i += 1
        continue

    para.append(st)
    i += 1

flush_para()

body = "\n".join(out)

# 目录
toc = re.findall(r'<h2 id="(s\d+)">(.*?)</h2>', body)
toc_html = '<div class="toc"><b>目录</b><br>' + "".join(
    '<a href="#%s">%s</a><br>' % (a, re.sub(r"<.*?>", "", b)) for a, b in toc
) + "</div>"

page = (
    "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
    "<title>每日操作命令手册 · 期货风控系统</title>"
    "<style>%s</style></head><body><div class='wrap'>%s%s</div></body></html>"
    % (STYLE, toc_html, body)
)

open(OUT, "w", encoding="utf-8").write(page)
print("生成:", OUT, len(page), "字节")
print("h2 章节:", len(toc))
print("表格:", body.count("<table>"), " 代码块:", body.count("<pre>"))
