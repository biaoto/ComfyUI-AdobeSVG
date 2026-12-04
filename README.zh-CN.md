# ComfyUI Adobe SVG

让 **Adobe Illustrator 真的能打开**的 SVG —— 专治 [Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) 这类图像转矢量模型产出的文件。

[English](README.md) | 中文

---

## 问题

Unlimited-SVG 出的 SVG，浏览器渲染完全正常，XML 也合法，但 Illustrator 会报：

```
此 SVG 无效。请在打开之前进行验证。
无法完成操作，因为出现未知错误。[STEX]
```

**文件没坏**。是 Illustrator 的 SVG 1.1 导入器比规范严格得多，基本只认它自己导出的那种方言。

## 它到底不认什么

| 原写法 | Illustrator 的反应 | 本节点的处理 |
|---|---|---|
| `font-size` / `font-weight` / `text-anchor` 挂在父 `<g>` 上靠继承 | 文本引擎抛 **STEX** | 全部显式化，`<text>` 不再依赖继承 |
| `font-family="'Arial','Helvetica',sans-serif"` 多值回退栈 | 被当成一个字体名，匹配失败 | 只写单个字体名 |
| `textLength` + `lengthAdjust` | 被忽略，排版漂移 | 删除，按真实字宽重算坐标 |
| `<use href="#gear">`（SVG2 裸 href） | 规范校验阶段报**无效** | 展开成真实 `<path>` |
| `viewBox="68 0 887.5 1024"` 原点非零 | 画板错位 | 包一层 `translate` 归零 |
| 4 KB 的 `<metadata>`（ComfyUI 工作流 JSON） | 弹"不支持的特性" | 删除 |
| `<style>` 里的 `.st0{}` 类 | 时好时坏 | 内联成属性，再按 AI 的写法重建 |

## 安装

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/biaoto/ComfyUI-AdobeSVG
```

或者下载 zip 解压到 `custom_nodes/`，重启 ComfyUI。

依赖：

- **lxml** —— 必需
- **fonttools** —— 可选。装了能算精确字宽、把文字转轮廓；不装则用 CJK ≈ 1em 的启发式（中文误差 < 0.5%）

多数 ComfyUI 环境已经自带。

## 节点

### Adobe SVG
`SVG 进 → SVG 出`，不落盘，可继续接核心 **Save SVG**。

| 参数 | 说明 |
|---|---|
| `保留可编辑文字` | **开**：文字仍是 `<text>`，进 AI 后能双击改字<br>**关**：文字转轮廓，任何版本都能开，但改不了字 |
| `svg` / `svg_text` | 接 Unlimited-SVG 的 SVG 输出，或直接粘代码 |

字体**自动判断系统**（Windows 微软雅黑 / macOS 苹方 / Linux Noto Sans CJK），不需要也不允许手填。

输出：`svg`（给下游节点）+ `svg_text`（纯文本）。

### Adobe SVG (保存)
转换完直接写 `ComfyUI/output/svg/adobe_00001_.svg`，自动编号不覆盖，**并在节点上直接预览 SVG**。只有一个输出：`svg`。

> **关于 SVG 类型**：新版 ComfyUI 的 `SVG` 不是字符串，而是 `data: list[BytesIO]` 的对象（核心 Save SVG 会 `svg_bytes.seek(0); read()`）。本节点两头都做了适配：输入能吃 `SVG` 对象 / `BytesIO` / `bytes` / `str`，输出优先返回同款对象，所以能直接接核心 `Save SVG`；老版本 ComfyUI 自动退回字符串。

## 接法

```
[Load / Generate Image]
   │
[Unlimited-SVG 节点]
   │ SVG
[Adobe SVG]            ← 这里
   │ SVG
[Adobe SVG (保存)]     → output/svg/adobe_00001_.svg
```

不需要中间节点时，`Unlimited-SVG → Adobe SVG (保存)` 也行。

## 该开还是该关「保留可编辑文字」

| 场景 | 建议 |
|---|---|
| AI 2020+，要改字、换字体、调字号 | **开** |
| AI 仍报 STEX / 无效 | **关**（转轮廓百分百能开） |
| 要发给别人 | **关**（不依赖字体，谁打开都一样） |
| 文字要参与后续排版 | **开** |

## 实现

`adobe_svg_core.py` 是一条固定流水线，顺序有讲究：

1. **展开 `<use>`** —— 深拷贝目标、合并属性、叠加 transform，最多递归 6 层防环
2. **内联 `<style>`** —— 解析 `.class{...}` 写回属性，删掉 `<style>`
3. **重写文本** —— 按真实 advance 算宽度，把 `text-anchor="middle"` 换算成左边缘，输出 `transform="matrix(1 0 0 1 x y)"` + CSS 类；或走 fontTools 取轮廓转 `<path>`
4. **viewBox 归零** —— 非零原点包一层 `translate`
5. **清理** —— metadata、title/desc、重复 id、`baseProfile`
6. **序列化** —— AI 风格的头注释

顺带兼容了 **Illustrator 自己导出的 SVG**：它带 `<!DOCTYPE ... [实体声明]>`，直接喂 lxml 会解析失败，所以先做 DOCTYPE/实体预清洗。

## 已知限制

- 上游完全没产出 SVG（生成失败 / 被中断）时，两个节点**静默跳过**：不报错、不打印、不写文件。想知道原因就把上游的 `svg_code` 接个预览看
- `<tspan>` 的复杂排版会压平成一段文字（内容保留，逐字样式丢失）
- 内嵌位图 `<image>` 原样保留，不转矢量
- `<filter>` 原样保留，AI 支持程度取决于版本
- 开着「保留可编辑文字」且目标机器缺字体时，AI 会替换字体导致排版漂移；要绝对稳定就转轮廓
- 只处理 SVG 1.1 子集，不保证覆盖 SVG 2 特性

## 测试

```bash
python tests/smoke_test.py
```

断言覆盖：use 展开、CSS 内联、textLength 移除、metadata 删除、anchor 消除、viewBox 归零、轮廓转换、文件落盘。

## 许可证

MIT —— 见 [LICENSE](LICENSE)。
