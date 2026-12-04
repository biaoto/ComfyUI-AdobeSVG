# -*- coding: utf-8 -*-
"""离线冒烟测试:不启动 ComfyUI,用桩替换 folder_paths,跑通两个节点。

用法:
    python tests/smoke_test.py
"""
import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

# --- 桩:ComfyUI 的 folder_paths ---
stub = types.ModuleType("folder_paths")
stub.get_output_directory = lambda: os.path.join(HERE, "_out")
sys.modules["folder_paths"] = stub

# --- 以包的形式导入,和 ComfyUI 的加载方式一致(目录名带连字符也没问题) ---
spec = importlib.util.spec_from_file_location(
    "ComfyUI_AdobeSVG",
    os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT],
)
pkg = importlib.util.module_from_spec(spec)
sys.modules["ComfyUI_AdobeSVG"] = pkg
spec.loader.exec_module(pkg)

AdobeSVG = pkg.NODE_CLASS_MAPPINGS["AdobeSVG"]
AdobeSVGSave = pkg.NODE_CLASS_MAPPINGS["AdobeSVGSave"]
as_svg_strings = pkg.nodes.as_svg_strings if hasattr(pkg, "nodes") else None

SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200" viewBox="40 0 400 200">
  <metadata><![CDATA[{"workflow":1}]]></metadata>
  <defs><path id="gear" d="M10 0H20L22 6 28 10 34 6 40 12 36 18 40 24H30L28 18 22 14 16 18 10 12 14 6Z"/></defs>
  <style type="text/css">.a{fill:#333;} .b{font-size:40px;}</style>
  <g font-size="20" text-anchor="middle" fill="#111">
    <text x="200" y="60" class="b" textLength="180" lengthAdjust="spacingAndGlyphs">测试文字</text>
  </g>
  <use href="#gear" fill="#888" transform="translate(10 100)"/>
</svg>"""


def payload(out) -> str:
    """把节点输出(SVG 对象或字符串)统一成文本。"""
    data = getattr(out, "data", None)
    if isinstance(data, (list, tuple)) and data:
        item = data[0]
        v = item.getvalue() if hasattr(item, "getvalue") else item
        return v.decode("utf-8") if isinstance(v, (bytes, bytearray)) else str(v)
    return str(out)


def main():
    ok = 0

    print("--- AdobeSVG (keep editable text) ---")
    out_obj, out_text = AdobeSVG().convert(True, None, SAMPLE)
    svg = payload(out_obj)
    assert "<text" in svg, "text should be kept"
    assert "textLength" not in svg, "textLength should be gone"
    assert "<use" not in svg, "<use> should be flattened"
    assert "<metadata" not in svg, "metadata should be stripped"
    assert "text-anchor" not in svg, "text-anchor should be resolved"
    assert "matrix(" in svg, "text should be positioned with a matrix"
    assert 'viewBox="0 0 400 200"' in svg, "viewBox should be normalized"
    assert isinstance(out_text, str) and out_text.strip()
    assert as_svg_strings(out_obj)[0] == out_text  # 对象与文本一致
    print("OK  %d bytes" % len(svg.encode()))
    ok += 1

    print("--- AdobeSVG (outline) ---")
    out2, _ = AdobeSVG().convert(False, None, SAMPLE)
    svg2 = payload(out2)
    if "<text" in svg2:
        # 没有 fonttools / 字体时节点会安全退回保留文字,这里跳过而不是失败
        print("SKIP  outline unavailable on this machine (no fonttools/font)")
    else:
        assert "<path" in svg2
        print("OK  %d bytes" % len(svg2.encode()))
        ok += 1

    print("--- AdobeSVGSave (write + preview) ---")
    res = AdobeSVGSave().save("svg/test", True, None, SAMPLE)
    assert len(res["result"]) == 1, "the filepath socket must be gone, only svg remains"
    imgs = res["ui"]["images"]
    assert imgs and imgs[0]["filename"].endswith(".svg"), "node must expose an svg preview"
    path = os.path.join(os.path.join(HERE, "_out"), imgs[0]["subfolder"], imgs[0]["filename"])
    assert os.path.exists(path), path
    body = open(path, encoding="utf-8").read()
    assert body.startswith("<?xml"), "must start with an XML declaration"
    print("OK  %s  %d bytes (preview entry ok)" % (path, len(body.encode())))
    ok += 1

    print("--- font auto-detection ---")
    from adobe_svg_core import Options as CoreOptions, detect_font_family

    fam = detect_font_family()
    assert isinstance(fam, str) and fam.strip(), "font family must be a non-empty string"
    assert CoreOptions().font_family == fam, "Options should default to the detected font"
    assert "字体名" not in AdobeSVG.INPUT_TYPES()["required"], "font widget must be gone"
    assert "字体名" not in AdobeSVGSave.INPUT_TYPES()["required"], "font widget must be gone"
    print("OK  detected font = %s (no font widget)" % fam)
    ok += 1

    print("--- empty upstream: silent passthrough ---")
    import io

    class FakeSVG:                      # 模拟上游返回的空 SVG 对象
        def __init__(self, payload):
            self.data = [io.BytesIO(payload)]

    for bad, label in [("", "empty str"), (None, "None"), (FakeSVG(b""), "empty BytesIO")]:
        # 不抛异常、不打日志、不产生文件
        out_obj, out_text = AdobeSVG().convert(True, bad, "")
        assert out_text == "", "empty input should yield an empty text output"
        print("OK  %s -> silent (convert)" % label)
        ok += 1

    before = set()
    out_root = os.path.join(HERE, "_out")
    if os.path.isdir(out_root):
        for root, _, files in os.walk(out_root):
            before.update(os.path.join(root, f) for f in files)

    res = AdobeSVGSave().save("svg/test", True, FakeSVG(b""), "")
    assert res["result"] and len(res["result"]) == 1, "only the svg socket should remain"
    after = set()
    if os.path.isdir(out_root):
        for root, _, files in os.walk(out_root):
            after.update(os.path.join(root, f) for f in files)
    assert before == after, "empty input must not write any file"
    print("OK  empty upstream -> silent (save), no file written")
    ok += 1

    print("\n%d checks passed" % ok)


if __name__ == "__main__":
    main()
