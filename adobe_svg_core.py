# -*- coding: utf-8 -*-
"""
adobe_svg_core —— 把任意 SVG(尤其是 Unlimited-SVG 的输出)洗成 Illustrator 能吃下的形状。

核心结论来自实战:Illustrator 的 SVG 导入器只认它自己那种写法。具体地,

  * 文本属性(font-size / font-weight / text-anchor)挂在父 <g> 上靠继承 → 文本引擎抛 STEX
  * font-family 写成多值回退栈 'A','B',sans-serif          → 被当成一个字体名,匹配失败
  * <use href="#x">  用 SVG2 裸 href                          → 规范校验阶段就报"此 SVG 无效"
  * textLength / lengthAdjust                                 → 被忽略但会带乱排版
  * viewBox 原点不在 0,0                                      → 画板错位
  * 4 KB 的 <metadata>(ComfyUI 工作流 JSON)                    → 弹"不支持的特性"

所以这里做六件事:展开 use、内联 CSS、归一化文本、归零 viewBox、清 metadata、可选转轮廓。

不依赖 fontTools。装了 fontTools 会用它算精确字宽;没装就用 CJK≈1em 的启发式,
对齐误差在 0.5% 以内(CJK 等宽 1em 是真实情况)。
"""
from __future__ import annotations

import copy
import math
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

from lxml import etree

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
NS = {"s": SVG_NS}

# 常见中文字体在三大平台的位置,用于转轮廓和精确字宽
FONT_CANDIDATES = [
    # Windows
    r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\msyh.ttf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
]

# AI 导出文件里常见的 Adobe 专有实体,解析前先替换掉,免得 lxml 抱怨
_ADOBE_ENTITIES = {
    "ns_extend": "http://ns.adobe.com/Extensibility/1.0/",
    "ns_ai": "http://ns.adobe.com/AdobeIllustrator/10.0/",
    "ns_graphs": "http://ns.adobe.com/Graphs/1.0/",
    "ns_vars": "http://ns.adobe.com/Variables/1.0/",
    "ns_imrep": "http://ns.adobe.com/ImageReplacement/1.0/",
    "ns_sfw": "http://ns.adobe.com/SaveForWeb/1.0/",
    "ns_custom": "http://ns.adobe.com/GenericCustomNamespace/1.0/",
    "ns_adobe_xpath": "http://ns.adobe.com/XPath/1.0/",
}

# 系统里按优先级找一款中文字体,自动决定写进 SVG 的 font-family
_CJK_FONT_CANDIDATES = [
    # (存在的文件, 字体族名)
    (r"C:\Windows\Fonts\msyh.ttc", "Microsoft YaHei"),      # Windows 微软雅黑
    (r"C:\Windows\Fonts\msyhbd.ttc", "Microsoft YaHei"),
    (r"C:\Windows\Fonts\simhei.ttf", "SimHei"),             # Windows 黑体
    ("/System/Library/Fonts/PingFang.ttc", "PingFang SC"),  # macOS 苹方
    ("/System/Library/Fonts/STHeiti Light.ttc", "Heiti SC"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "Noto Sans CJK SC"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "Noto Sans CJK SC"),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", "Noto Sans CJK SC"),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "WenQuanYi Zen Hei"),
]


def detect_font_family() -> str:
    """自动挑一款系统里真实存在的中文字体。

    不再让用户手填:填错了 AI 只会替换字体,排版漂移,还不如按系统判断。
    """
    for path, family in _CJK_FONT_CANDIDATES:
        if os.path.exists(path):
            return family
    return "sans-serif"


@dataclass
class Options:
    """转换选项,全部有保守默认值。"""

    keep_text: bool = True            # True=保留可编辑文本(AI 写法) False=全部转轮廓
    font_family: str = field(default_factory=detect_font_family)  # 自动判断系统字体
    normalize_viewbox: bool = True    # viewBox 原点归零
    flatten_use: bool = True          # 展开 <use>
    inline_css: bool = True           # <style> 里的类内联成属性
    strip_metadata: bool = True       # 删 <metadata>
    add_ai_header: bool = True        # 加 AI 风格的 XML 头 + DOCTYPE 注释
    integer_coords: bool = False      # 坐标取整(会损失精度,别开)
    font_path: Optional[str] = None   # 转轮廓用的字体文件,None=自动找


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _tag(el) -> str:
    try:
        return etree.QName(el).localname
    except Exception:
        return ""


def _fmt(v: float, nd: int = 4) -> str:
    s = ("%." + str(nd) + "f") % float(v)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _num(v, default=0.0) -> float:
    if v is None:
        return default
    s = str(v).strip()
    for unit in ("px", "pt", "mm", "cm", "in"):
        if s.endswith(unit):
            s = s[: -len(unit)]
            break
    try:
        return float(s)
    except ValueError:
        return default


def _inherit(el, attr, default=None):
    cur = el
    while cur is not None:
        if cur.get(attr) is not None:
            return cur.get(attr)
        cur = cur.getparent()
    return default


def _prestrip(text: str) -> str:
    """去掉 DOCTYPE(含内部子集)和 Adobe 实体,让 lxml 能干净解析 AI 自己导出的文件。"""
    # DOCTYPE ... [ ... ] 或 DOCTYPE ...>
    out = []
    i, n = 0, len(text)
    while i < n:
        j = text.find("<!DOCTYPE", i)
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j])
        k = text.find("[", j)
        gt = text.find(">", j)
        if k != -1 and (gt == -1 or k < gt):
            depth, p = 0, k
            while p < n:
                if text[p] == "[":
                    depth += 1
                elif text[p] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                p += 1
            end = text.find(">", p)
            i = (end + 1) if end != -1 else n
        else:
            i = (gt + 1) if gt != -1 else n
    text = "".join(out)

    for name, uri in _ADOBE_ENTITIES.items():
        text = text.replace("&%s;" % name, uri)
    # 剩余未定义的实体一律清空,避免解析中断
    text = re.sub(r"&([A-Za-z_][\w.\-]*);",
                  lambda m: m.group(0) if m.group(1) in ("amp", "lt", "gt", "quot", "apos") else "",
                  text)
    return text


def _parse(svg_text: str):
    parser = etree.XMLParser(remove_blank_text=True, huge_tree=True,
                             resolve_entities=True, no_network=True)
    try:
        return etree.ElementTree(etree.fromstring(_prestrip(svg_text).encode("utf-8"), parser))
    except etree.XMLSyntaxError:
        # 再退一步:去掉 XML 声明后重试
        body = re.sub(r"^\s*<\?xml[^>]*\?>", "", svg_text)
        return etree.ElementTree(etree.fromstring(_prestrip(body).encode("utf-8"), parser))


# --------------------------------------------------------------------------- #
# 1. 展开 <use>
# --------------------------------------------------------------------------- #
def expand_use(root, report):
    ids = {el.get("id"): el for el in root.iter() if el.get("id")}
    for _ in range(6):                      # 防嵌套死循环
        uses = [u for u in root.iter("{%s}use" % SVG_NS)]
        if not uses:
            break
        done = 0
        for use in uses:
            ref = use.get("href") or use.get("{%s}href" % XLINK_NS) or ""
            if not ref.startswith("#"):
                continue
            target = ids.get(ref[1:])
            if target is None:
                continue
            new = copy.deepcopy(target)
            new.attrib.pop("id", None)
            for k, v in use.attrib.items():
                local = etree.QName(k).localname
                if local in ("href", "id"):
                    continue
                if local == "transform":
                    # use 上的 transform 要套在外面,和元素自身的 transform 叠加
                    t_use, t_own = v, new.get("transform")
                    new.set("transform", "{} {}".format(t_use, t_own).strip() if t_own else t_use)
                elif k not in new.attrib:
                    new.set(k, v)
            use.getparent().replace(use, new)
            done += 1
        report["use_expanded"] += done
        if not done:
            break


# --------------------------------------------------------------------------- #
# 2. 内联 CSS
# --------------------------------------------------------------------------- #
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def inline_css(root, report):
    styles = [s for s in root.iter("{%s}style" % SVG_NS)]
    if not styles:
        return
    rules = {}
    for st in styles:
        css = "".join(st.itertext())
        for sel, body in _RULE.findall(css):
            sel = sel.strip()
            if not sel.startswith("."):
                continue
            decls = {}
            for part in body.split(";"):
                if ":" not in part:
                    continue
                k, v = part.split(":", 1)
                decls[k.strip()] = v.strip()
            if decls:
                rules[sel[1:].strip()] = decls

    for el in root.iter():
        cls = el.get("class")
        if not cls:
            continue
        merged = {}
        for name in cls.split():
            merged.update(rules.get(name, {}))
        for k, v in merged.items():
            if el.get(k) is None:
                el.set(k, v)
        el.attrib.pop("class", None)
        report["class_inlined"] += 1

    for st in styles:
        st.getparent().remove(st)


# --------------------------------------------------------------------------- #
# 3. 文本处理
# --------------------------------------------------------------------------- #
def _load_font(opts: Options):
    """有 fontTools 就用精确字宽/轮廓,没有就返回 None。"""
    try:
        from fontTools.ttLib import TTFont, TTCollection
    except Exception:
        return None
    paths = [opts.font_path] if opts.font_path else FONT_CANDIDATES
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        try:
            if p.lower().endswith(".ttc"):
                f = TTCollection(p).fonts[0]
            else:
                f = TTFont(p)
            return {"font": f, "cmap": f.getBestCmap(), "hmtx": f["hmtx"],
                    "glyphset": f.getGlyphSet(), "upem": f["head"].unitsPerEm,
                    "path": p}
        except Exception:
            continue
    return None


# 无 fontTools 时的等宽近似:CJK 正好 1em,拉丁字符按平均宽度估
def _em_width(ch: str) -> float:
    o = ord(ch)
    if o > 0x2E7F:            # CJK / 全角标点
        return 1.0
    if ch in " \u00a0":
        return 0.5
    if ch in ".,:;'|!\u00b7\u2022":
        return 0.28
    if ch.isupper():
        return 0.68
    return 0.55


def _text_width(text: str, size: float, font, bold: bool) -> float:
    if font:
        s = size / font["upem"]
        w = 0.0
        for ch in text:
            g = font["cmap"].get(ord(ch))
            adv = font["hmtx"][g][0] if g and g in font["hmtx"].metrics else 0
            w += adv * s
        return w
    return sum(_em_width(c) for c in text) * size


def _is_bold(weight: str) -> bool:
    w = (weight or "400").lower()
    if w in ("bold", "bolder"):
        return True
    try:
        return float(w) >= 600
    except ValueError:
        return False


def rewrite_text(root, opts: Options, report):
    """把 <text> 改写成 Illustrator 认可的形态,或直接转成 <path>。"""
    texts = list(root.iter("{%s}text" % SVG_NS))
    if not texts:
        return
    font = _load_font(opts)
    report["font_used"] = (font["path"] if font else "heuristic")
    report["text_count"] = len(texts)

    if not opts.keep_text:
        if font is None:
            report["warn"] = "no fontTools/font found, fallback to keep_text"
        else:
            _outline_texts(root, font, report)
            return

    # ---- 保留文本:逐条重写 ----
    classes = {}
    css = []

    def cls_for(size, bold, fill):
        key = (_fmt(size, 2), bold, fill)
        if key not in classes:
            name = "adobe-t%d" % (len(classes) + 1)
            classes[key] = name
            decl = ["font-family:'%s'" % opts.font_family,
                    "font-size:%spx" % _fmt(size, 3)]
            if bold:
                decl.append("font-weight:bold")
            if fill:
                decl.append("fill:%s" % fill)
            css.append(".%s{%s;}" % (name, ";".join(decl)))
        return classes[key]

    for el in texts:
        text = "".join(el.itertext())
        if not text.strip():
            el.getparent().remove(el)
            continue
        size = _num(_inherit(el, "font-size", "16"), 16.0)
        bold = _is_bold(_inherit(el, "font-weight", "400"))
        fill = _inherit(el, "fill", "#000")
        x = _num(el.get("x"), 0.0)
        y = _num(el.get("y"), 0.0)
        anchor = (_inherit(el, "text-anchor", "start") or "start").lower()

        w = _text_width(text, size, font, bold)
        if anchor == "middle":
            x -= w / 2.0
        elif anchor == "end":
            x -= w

        new = etree.Element("{%s}text" % SVG_NS)
        new.set("transform", "matrix(1 0 0 1 %s %s)" % (_fmt(x), _fmt(y)))
        new.set("class", cls_for(size, bold, fill))
        new.text = text
        el.getparent().replace(el, new)

    # 清掉一切继承式文本属性 —— 这是 STEX 的主因
    for attr in ("font-size", "font-family", "font-weight", "font-style",
                 "text-anchor", "textLength", "lengthAdjust", "letter-spacing"):
        for el in root.iter():
            if el.get(attr) is not None:
                el.attrib.pop(attr, None)

    style = etree.Element("{%s}style" % SVG_NS)
    style.set("type", "text/css")
    style.text = "\n\t" + "\n\t".join(css) + "\n"
    root.insert(0, style)
    report["text_rewritten"] = len(texts)


def _outline_texts(root, font, report):
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen

    for el in list(root.iter("{%s}text" % SVG_NS)):
        text = "".join(el.itertext())
        if not text.strip():
            el.getparent().remove(el)
            continue
        size = _num(_inherit(el, "font-size", "16"), 16.0)
        fill = _inherit(el, "fill", "#000")
        x = _num(el.get("x"), 0.0)
        y = _num(el.get("y"), 0.0)
        anchor = (_inherit(el, "text-anchor", "start") or "start").lower()
        s = size / font["upem"]

        advances = []
        for ch in text:
            g = font["cmap"].get(ord(ch))
            adv = font["hmtx"][g][0] if g and g in font["hmtx"].metrics else 0
            advances.append((g, adv))
        total = sum(a for _, a in advances) * s
        pen_x = x - total / 2.0 if anchor == "middle" else (x - total if anchor == "end" else x)

        chunks = []
        for g, adv in advances:
            if g and g in font["glyphset"]:
                pen = SVGPathPen(font["glyphset"], ntos=lambda v: _fmt(v, 2))
                font["glyphset"][g].draw(TransformPen(pen, (s, 0, 0, -s, pen_x, y)))
                cmd = pen.getCommands()
                if cmd:
                    chunks.append(cmd)
            pen_x += adv * s

        if not chunks:
            el.getparent().remove(el)
            continue
        p = etree.Element("{%s}path" % SVG_NS)
        p.set("d", " ".join(chunks))
        p.set("fill", fill)
        el.getparent().replace(el, p)
        report["text_outlined"] = report.get("text_outlined", 0) + 1


# --------------------------------------------------------------------------- #
# 4. viewBox 归零
# --------------------------------------------------------------------------- #
def normalize_viewbox(root, opts: Options, report):
    vb = root.get("viewBox")
    if vb:
        parts = [_num(t) for t in re.split(r"[,\s]+", vb.strip()) if t]
        if len(parts) != 4:
            return
        minx, miny, vw, vh = parts
    else:
        vw, vh = _num(root.get("width"), 100), _num(root.get("height"), 100)
        minx = miny = 0.0
    if minx == 0 and miny == 0:
        root.set("viewBox", "0 0 %s %s" % (_fmt(vw), _fmt(vh)))
        return

    content = [c for c in list(root) if _tag(c) not in ("defs", "style", "title", "desc")]
    wrapper = etree.SubElement(root, "{%s}g" % SVG_NS)
    wrapper.set("id", "artwork")
    wrapper.set("transform", "translate(%s,%s)" % (_fmt(-minx), _fmt(-miny)))
    for c in content:
        root.remove(c)
        wrapper.append(c)
    # 放到 defs/style 之后
    anchor = None
    for c in list(root):
        if _tag(c) in ("defs", "style", "title", "desc"):
            anchor = c
    if anchor is not None:
        anchor.addnext(wrapper)
    root.set("viewBox", "0 0 %s %s" % (_fmt(vw), _fmt(vh)))
    report["viewbox_shifted"] = True


# --------------------------------------------------------------------------- #
# 5. 杂项清理
# --------------------------------------------------------------------------- #
def sanitize(root, opts: Options, report):
    if opts.strip_metadata:
        for md in list(root.iter("{%s}metadata" % SVG_NS)):
            md.getparent().remove(md)
            report["metadata_removed"] += 1

    for el in list(root.iter("{%s}title" % SVG_NS)) + list(root.iter("{%s}desc" % SVG_NS)):
        el.getparent().remove(el)

    # 重复 id 会让 AI 的导入器犯迷糊
    seen = set()
    for el in root.iter():
        i = el.get("id")
        if not i:
            continue
        if i in seen:
            el.attrib.pop("id", None)
        else:
            seen.add(i)

    root.set("version", "1.1")
    root.set("preserveAspectRatio", "xMidYMid meet") if root.get("preserveAspectRatio") is None else None
    for attr in ("baseProfile", "xml:space"):
        if root.get(attr) is not None:
            root.attrib.pop(attr, None)


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def convert_svg(svg_text: str, opts: Optional[Options] = None) -> tuple[str, dict]:
    """返回 (转换后的 svg 文本, 报告 dict)。"""
    opts = opts or Options()
    if svg_text is None or not str(svg_text).strip():
        raise ValueError(
            "SVG 内容为空(0 字节):上游没有产出有效 SVG。"
            "本节点只转换非空 SVG,请检查生成节点这次的输出。"
        )
    report = {"use_expanded": 0, "class_inlined": 0, "metadata_removed": 0,
              "text_count": 0, "text_rewritten": 0, "viewbox_shifted": False}

    tree = _parse(svg_text)
    root = tree.getroot()
    if _tag(root) != "svg":
        raise ValueError("不是 SVG:根元素是 <%s>" % _tag(root))

    if opts.flatten_use:
        expand_use(root, report)
    if opts.inline_css:
        inline_css(root, report)
    rewrite_text(root, opts, report)
    if opts.normalize_viewbox:
        normalize_viewbox(root, opts, report)
    sanitize(root, opts, report)

    body = etree.tostring(root, pretty_print=True, encoding="unicode")
    if opts.integer_coords:
        body = re.sub(r"(\d+)\.\d+", r"\1", body)

    head = '<?xml version="1.0" encoding="utf-8"?>\n'
    if opts.add_ai_header:
        head += ('<!-- Converted by AdobeSVG for ComfyUI | '
                 'Illustrator-compatible SVG 1.1 -->\n')
    report["bytes"] = len(body.encode("utf-8"))
    return head + body, report


def convert_file(src: str, dst: str, opts: Optional[Options] = None) -> dict:
    with open(src, "r", encoding="utf-8-sig") as f:
        text = f.read()
    out, report = convert_svg(text, opts)
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    report["out"] = dst
    return report


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("用法: python adobe_svg_core.py 输入.svg 输出.svg [--outline]")
        sys.exit(1)
    o = Options(keep_text="--outline" not in sys.argv)
    print(convert_file(sys.argv[1], sys.argv[2], o))
