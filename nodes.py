# -*- coding: utf-8 -*-
"""
ComfyUI 节点:Adobe SVG
======================

把 Unlimited-SVG(或任何来源)的 SVG 洗成 Illustrator 能直接打开的格式。

两个节点:
  AdobeSVG      输入 SVG → 输出 Illustrator 兼容 SVG(可继续接核心 Save SVG)
  AdobeSVGSave  输入 SVG → 转换后直接落盘成 .svg

关于 SVG 类型:新版 ComfyUI 的核心 SVG 类型不是字符串,而是
`comfy_api.latest._util.image_types.SVG` 对象,内部是 `data: list[BytesIO]`。
所以这里两头都做了兼容 —— 输入能吃 str/bytes/BytesIO/SVG 对象,输出优先返回
同款对象(这样能直接接核心 Save SVG),拿不到时退回字符串(老版本 ComfyUI)。
"""
from __future__ import annotations

import os
from io import BytesIO

import folder_paths

from .adobe_svg_core import Options, convert_svg

CATEGORY = "AdobeSVG"

EMPTY_SVG_MESSAGE = (
    "%s: 上游没有输出有效 SVG(内容为空)。\n"
    "常见原因:Unlimited-SVG 这次生成失败 / 被中断 / 提前结束,或它的 svg 输出是个空对象。\n"
    "排查:把上游的 svg_code 或 raw_text 接到 PreviewAny 看一眼;如果那里也是空的,"
    "说明问题在生成端(重跑、调大 max_new_tokens、换 task_preset),不是本节点。"
)


# --------------------------------------------------------------------------- #
# SVG 类型适配
# --------------------------------------------------------------------------- #
def _decode(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, (bytes, bytearray)):
        return bytes(item).decode("utf-8", "replace")
    if hasattr(item, "getvalue"):           # BytesIO
        v = item.getvalue()
        return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else str(v)
    return str(item)


def _flatten(value) -> list:
    """递归拆出所有可能的 SVG 负载,不做过早的字符串化。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (bytes, bytearray)):
        return [bytes(value).decode("utf-8", "replace")]
    if hasattr(value, "getvalue"):          # BytesIO 必须先于 .data 判断
        return [_decode(value)]
    data = getattr(value, "data", None)
    if isinstance(data, (list, tuple)):
        out = []
        for item in data:
            out.extend(_flatten(item))
        return out
    if isinstance(value, dict):
        for k in ("svg", "svg_code", "text", "data", "value"):
            if k in value:
                return _flatten(value[k])
        return []
    for attr in ("svg", "svg_code", "text"):
        v = getattr(value, attr, None)
        if v is not None:
            return _flatten(v)
    return [_decode(value)]


def as_svg_strings(value) -> list[str]:
    """把任意形态的 SVG 输入拆成若干份**非空**的 SVG 文本。

    注意:空字符串 / 空 BytesIO 必须返回 [],而不是 [""] ——
    否则调用方会拿空串去解析,报出莫名其妙的 "Document is empty"。
    """
    return [s for s in _flatten(value) if s and s.strip()]


def make_svg_object(payloads: list[str]):
    """优先返回核心 SVG 类型对象,保证能直连核心 Save SVG。"""
    for path in ("comfy_api.latest._util.image_types", "comfy_api._util.image_types"):
        try:
            mod = __import__(path, fromlist=["SVG"])
            return mod.SVG([BytesIO(p.encode("utf-8")) for p in payloads])
        except Exception:
            continue
    return payloads[0] if len(payloads) == 1 else "\n".join(payloads)


def _opts(keep_text: bool, font_name: str) -> Options:
    return Options(keep_text=bool(keep_text),
                   font_family=(font_name or "Microsoft YaHei").strip())


# --------------------------------------------------------------------------- #
# 节点 1:转换
# --------------------------------------------------------------------------- #
class AdobeSVG:
    """SVG → Illustrator 兼容 SVG(不落盘)。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "保留可编辑文字": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "开=文字仍是 <text>,进 AI 后可直接改字;"
                               "关=文字转轮廓路径,任何版本都能开,但不能再改字",
                }),
                "字体名": ("STRING", {"default": "Microsoft YaHei"}),
            },
            "optional": {
                "svg": ("SVG", {"forceInput": True}),
                "svg_text": ("STRING", {"multiline": True, "default": ""}),
            },
        }

    RETURN_TYPES = ("SVG", "STRING")
    RETURN_NAMES = ("svg", "svg_text")
    FUNCTION = "convert"
    CATEGORY = CATEGORY
    DESCRIPTION = "展开 <use>、内联样式、重写文本、归零 viewBox,产出 Illustrator 能打开的 SVG"

    def convert(self, 保留可编辑文字=True, 字体名="Microsoft YaHei", svg=None, svg_text=""):
        sources = as_svg_strings(svg) or as_svg_strings(svg_text)
        if not sources:
            raise ValueError(EMPTY_SVG_MESSAGE % "AdobeSVG")

        opts = _opts(保留可编辑文字, 字体名)
        outs = []
        for src in sources:
            out, report = convert_svg(src, opts)
            print("[AdobeSVG] 转换完成:", report)
            outs.append(out)
        return (make_svg_object(outs), outs[0])


# --------------------------------------------------------------------------- #
# 节点 2:转换并保存
# --------------------------------------------------------------------------- #
class AdobeSVGSave:
    """SVG → Illustrator 兼容 SVG → 写入 output 目录。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "文件名前缀": ("STRING", {"default": "svg/adobe"}),
                "保留可编辑文字": ("BOOLEAN", {"default": True}),
                "字体名": ("STRING", {"default": "Microsoft YaHei"}),
            },
            "optional": {
                "svg": ("SVG", {"forceInput": True}),
                "svg_text": ("STRING", {"multiline": True, "default": ""}),
            },
        }

    RETURN_TYPES = ("SVG", "STRING")
    RETURN_NAMES = ("svg", "filepath")
    FUNCTION = "save"
    CATEGORY = CATEGORY
    OUTPUT_NODE = True
    DESCRIPTION = "转换后直接保存为 .svg,文件名自动编号"

    def save(self, 文件名前缀="svg/adobe", 保留可编辑文字=True,
             字体名="Microsoft YaHei", svg=None, svg_text=""):
        sources = as_svg_strings(svg) or as_svg_strings(svg_text)
        if not sources:
            raise ValueError(EMPTY_SVG_MESSAGE % "AdobeSVGSave")

        opts = _opts(保留可编辑文字, 字体名)
        outs, reports = [], []
        for src in sources:
            out, report = convert_svg(src, opts)
            outs.append(out)
            reports.append(report)

        out_dir = folder_paths.get_output_directory()
        prefix = (文件名前缀 or "svg/adobe").replace("\\", "/").strip("/")
        full = os.path.join(out_dir, *[p for p in prefix.split("/") if p])
        folder = os.path.dirname(full) or out_dir
        os.makedirs(folder, exist_ok=True)

        base = os.path.basename(full) or "adobe"
        existing = {f for f in os.listdir(folder) if f.endswith(".svg")}
        n = 1
        while ("%s_%05d_.svg" % (base, n)) in existing:
            n += 1
        path = os.path.join(folder, "%s_%05d_.svg" % (base, n))

        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(outs[0])

        r = reports[0]
        info = ("[AdobeSVG] 已保存: {}\n"
                "use 展开 {} 处 | CSS 内联 {} 个 | 文本 {} 段({})\n"
                "viewBox 归零: {} | 体积 {} 字节").format(
            path.replace("\\", "/"),
            r.get("use_expanded", 0), r.get("class_inlined", 0),
            r.get("text_count", 0),
            "已转轮廓" if not 保留可编辑文字 else "保留可编辑",
            "是" if r.get("viewbox_shifted") else "否",
            r.get("bytes", 0))
        print(info)

        return {"ui": {"text": [info]},
                "result": (make_svg_object(outs), path.replace("\\", "/"))}
