# -*- coding: utf-8 -*-
"""
ComfyUI-AdobeSVG
把 Unlimited-SVG 等工具产出的 SVG 转换成 Illustrator 能直接打开的格式。
"""

try:  # ComfyUI 以包的形式加载 custom_nodes,优先相对导入
    from .nodes import AdobeSVG, AdobeSVGSave
except ImportError:  # 兜底:目录名被改过或加载方式不同的情况
    import os
    import sys

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from nodes import AdobeSVG, AdobeSVGSave

NODE_CLASS_MAPPINGS = {
    "AdobeSVG": AdobeSVG,
    "AdobeSVGSave": AdobeSVGSave,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "AdobeSVG": "Adobe SVG",
    "AdobeSVGSave": "Adobe SVG (保存)",
}

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]
