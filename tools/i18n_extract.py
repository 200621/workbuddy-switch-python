"""i18n 框架（中文抽取版）：自动把 index.html 的中文抽成 key→中文表。

用法（在仓库根目录）：
    python tools/i18n_extract.py            # 抽取并回写 index.html + i18n.js

机制：
* <script> 段内的中文字符串字面量（"…"/'…'）→ 替换为 t("k<n>")，中文进表；
  模板字符串与含占位符的串不动（人工处理，脚本会报告剩余量）。
* HTML 开标签 + 文本节点 → 开标签注入 data-i18n="key"，中文进表；
  运行时由 i18n.js 的 applyStatic() 按 key 替换文本（当前语言 zh 时原文不动）。
* i18n.js 生成 I18N.str = {key: 中文}；EN 表后续人工补，缺失回落中文。

幂等：key 由内容 hash 生成（同文同 key）；已抽取内容不含中文，天然跳过。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = ROOT / "wbspy" / "static" / "index.html"
JS = ROOT / "wbspy" / "static" / "i18n.js"

ZH = re.compile(r'[\u4e00-\u9fff]')


def key_for(text: str, seen: dict[str, str]) -> str:
    """稳定 key：内容 md5 前 6 位（同文同 key）。"""
    k = "t" + hashlib.md5(text.encode()).hexdigest()[:6] \
        if len(text) <= 12 and not re.search(r'[。！？：，、]', text) \
        else "k" + hashlib.md5(text.encode()).hexdigest()[:6]
    return seen.setdefault(text, k)


def main() -> None:
    src = HTML.read_text(encoding="utf-8")
    seen: dict[str, str] = {}
    table: dict[str, str] = {}

    # 0) 既有表读进来（幂等：保留既有 key→文本映射）
    if JS.exists():
        m = re.search(r'I18N\.str = \{(.*?)\};', JS.read_text(encoding="utf-8"),
                      re.S)
        if m:
            import json as _json0
            try:
                for k, v in _json0.loads("{" + m.group(1) + "}").items():
                    table[k] = v
                    seen.setdefault(v, k)
            except ValueError:
                pass

    # 按 <script>/</script> 分段，避免误伤脚本内注释
    parts = re.split(r'(<script>|</script>)', src)
    new_js = new_html = 0

    for i, part in enumerate(parts):
        if part == "<script>":
            # ---- script 段：中文字符串字面量 → t("key")（双/单引号都处理）----
            def js_repl(m: re.Match) -> str:
                nonlocal new_js
                raw = m.group(2)
                if "\\" in raw:
                    # 只还原常见转义；不能用 unicode_escape——它按 latin-1
                    # 解码，中文直接变乱码（v0.2.72 乱码事故的根因）
                    text = (raw.replace('\\"', '"').replace("\\'", "'")
                             .replace("\\n", "\n").replace("\\t", "\t")
                             .replace("\\\\", "\\"))
                else:
                    text = raw
                if "%s" in text or "${" in text:
                    return m.group(0)          # 占位/插值串：人工处理
                k = key_for(text, seen)
                table[k] = text
                new_js += 1
                # 整个引号字面量换成调用——保留引号会变成「字符串里含调用
                # 文本」，界面上直接显示 t("k…")（v0.2.72 显示事故的根因）
                return f't("{k}")'

            parts[i + 1] = re.sub(
                r'(["\'])((?:[^"\'\\\n]|\\.)*[\u4e00-\u9fff]'
                r'(?:[^"\'\\\n]|\\.)*)\1',
                js_repl, parts[i + 1])
        elif part != "</script>" and (i == 0 or parts[i - 1] != "<script>"):
            # ---- HTML 段（含 parts[0]）：开标签 + 中文文本节点 → data-i18n ----

            def tag_repl(m: re.Match, seg: str) -> str:
                nonlocal new_html
                tag, pre, text, post = m.group(1), m.group(2), m.group(3), m.group(4)
                if "data-i18n" in tag or "${" in text:
                    return m.group(0)
                # 属性值守卫：data-tip="…<b>中文</b>…" 这类「属性里带标签」
                # 的写法，注入 data-i18n="key" 会在属性值里引入裸引号，
                # HTML 从引号处提前闭合、后半截标签全变文本堆叠渲染
                # （v0.2.72 重叠事故根因）。行内引号数为奇 = 正处于属性值内。
                if seg[:m.start()].count('"') % 2 == 1:
                    return m.group(0)
                k = key_for(text.strip(), seen)
                table[k] = text.strip()
                new_html += 1
                # tag 形如 `<button class=…>`：属性插进 > 之前
                open_tag = tag[:-1].rstrip()
                sep = "" if open_tag.endswith(" ") or open_tag.endswith("\n") else " "
                return f'{open_tag}{sep}data-i18n="{k}">{pre}{text}{post}<'

            parts[i] = re.sub(
                r'(<[a-zA-Z][^<>]*>)'
                r'(\s*)([^<>\n]*[\u4e00-\u9fff][^<>\n]*)(\s*)<',
                lambda m, seg=parts[i]: tag_repl(m, seg), parts[i])

    src = "".join(parts)

    # 引入 i18n.js（若未引入；放在首个 <script> 前）
    if "i18n.js" not in src:
        src = src.replace("<script>",
                          '<script src="/static/i18n.js"></script>\n<script>', 1)

    HTML.write_text(src, encoding="utf-8")

    # 生成 i18n.js（json.dumps 负责引号/换行转义）
    import json as _json
    items = ",\n".join(f'  {_json.dumps(k)}: {_json.dumps(v, ensure_ascii=False)}'
                       for k, v in sorted(table.items()))
    JS.write_text(
        "// 自动生成：tools/i18n_extract.py —— 中文基准表；EN 表缺失时回落中文\n"
        "window.I18N = (window.I18N || {});\n"
        "I18N.str = {\n" + items + "\n};\n\n"
        "// 当前语言（localStorage 持久化；仅 zh 完整，en 留空回落）\n"
        "I18N.lang = localStorage.getItem('wbspy_lang') || 'zh';\n"
        "I18N.t = function (key) {\n"
        "  var s = I18N.str[key]; if (s == null) return key;\n"
        "  var tbl = I18N[I18N.lang];\n"
        "  return (tbl && tbl[key]) || s;\n"
        "};\n"
        "window.t = function (key) { return I18N.t(key); };   // 全局别名（页面脚本直接调 t()）\n"
        "// 静态文本替换（lang=zh 时原文即中文，无需动 DOM）\n"
        "I18N.applyStatic = function (root) {\n"
        "  if (I18N.lang === 'zh') return;\n"
        "  (root || document).querySelectorAll('[data-i18n]').forEach(function (el) {\n"
        "    var v = I18N.t(el.getAttribute('data-i18n'));\n"
        "    if (v) el.textContent = v;\n"
        "  });\n"
        "};\n"
        "document.addEventListener('DOMContentLoaded', function () { I18N.applyStatic(); });\n",
        encoding="utf-8")
    print(f"新增 JS 串 {new_js}，新增文本节点 {new_html}，表总条目 {len(table)}")


if __name__ == "__main__":
    main()
