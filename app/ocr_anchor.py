"""OCR-based question-number anchor detection for the answer sheet.

Why OCR instead of pure pixel heuristics:
  Two pixel-only attempts failed:
    1. leftmost-ink-cluster: found headers/footers, missed Q27 (scan window too high)
    2. narrow-glyph + neighbour test: 748 candidates passed, useless

  Windows built-in OCR (WinRT, zh-Hans-CN, no install needed) reads the printed
  numbers with correct POSITIONS even when the digit itself misreads:
      '1'  at (84‰, 337‰)   -> Q1's number
      '27' at (565‰, 129‰)  -> Q27's number
      '25' at (89‰, 554‰)   -> Q26's number (digit misread, position correct)

  For "is this question's number inside some box?", position is what matters,
  not the digit value. So OCR position is sufficient.

Design:
  1. Render page at 200 dpi.
  2. Run Windows OCR (PowerShell WinRT bridge) to get (text, x, y, w, h) words.
  3. Keep words that look like a question number: 1-2 digits, optionally with
     a dot, located LEFT of the answer content and with a score word nearby.
  4. Return their y positions; the caller checks whether each is covered by a box.

The OCR call is cached per image hash because it costs ~1s.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

# PowerShell WinRT bridge. Reuses one engine instance.
_PS_SCRIPT = r'''
param([string]$img)
$ErrorActionPreference = 'Stop'
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] | Out-Null
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $t) {
    $task = $asTaskGeneric.MakeGenericMethod($t).Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
    $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($img)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$lang = New-Object Windows.Globalization.Language "zh-Hans-CN"
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $engine) { Write-Output "ENGINE_NULL"; exit 1 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $result.Lines) {
    foreach ($word in $line.Words) {
        $r = $word.BoundingRect
        Write-Output ("{0}`t{1:F1}`t{2:F1}`t{3:F1}`t{4:F1}" -f $word.Text, $r.X, $r.Y, $r.Width, $r.Height)
    }
}
'''

_cache: dict[str, list[dict]] = {}


def _ocr_words(png: bytes, page_w: int, page_h: int) -> list[dict]:
    """跑一次 Windows OCR，返回 [{text,x,y,w,h}]（像素坐标）。结果按内容哈希缓存。"""
    key = hashlib.sha256(png).hexdigest()
    if key in _cache:
        return _cache[key]

    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "page.png"
        img.write_bytes(png)
        script = Path(td) / "ocr.ps1"
        script.write_text(_PS_SCRIPT, encoding="utf-8-sig")
        try:
            p = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), str(img)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
        except Exception:
            return []

    words = []
    for line in (p.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 5:
            continue
        try:
            words.append({
                "text": parts[0],
                "x": float(parts[1]), "y": float(parts[2]),
                "w": float(parts[3]), "h": float(parts[4]),
            })
        except ValueError:
            continue
    _cache[key] = words
    return words


_NUM_RE = re.compile(r"^\d{1,2}[.．、]?$")


def find_number_anchors(gray, dpi: int) -> list[dict]:
    """用 OCR 找印刷题号，返回 [{y_permille, x_permille, text}]。

    == 过滤依据（实测这张卡）==

    OCR 会把页眉、考生信息、学生手写数字都读成「1~2 位数字」，
    实测 200dpi 下共 37 个候选，其中只有 4 个是真题号：

        真题号                         位置
        Q1  「1」   x=203   y=551     (83.7‰, 337.0‰)
        Q26 「25」  x=215   y=916     (88.7‰, 554.1‰)   OCR 把 26 读成 25，位置对
        Q27 「27」  x=1369  y=214     (564.5‰, 129.5‰)
        Q28 未检出（OCR 漏读，改用几何兜底）

    区分「真题号」和「噪声」的三个条件：

      1. **位于栏的左边缘**：题号在每栏行首，x 与该栏内容左缘相差 < 40‰。
         页眉的 0/2023 在 x=200~800‰，考生信息的数字在 x=280~340‰，都不符合。
      2. **右侧紧邻分值或答题格**：`near_score=True`（同一行 ±25px 内有「分」字），
         或右侧 100px 内有成片墨迹（选择题的填涂格）。
      3. **不重复**：同一 y（±8px）只保留一个。

    条件 1、2 缺一不可——实测只加 `near_score` 时仍剩 17 个候选，
    只加位置时会把「选择题第 2/3 行」的题号也算进来（那些位置是对的，但
    它们本来就在 Q1 的大框里，不会造成误报，所以可以保留）。
    """
    import io

    arr_buf = io.BytesIO()
    gray.save(arr_buf, format="PNG")
    png = arr_buf.getvalue()
    W, H = gray.size

    words = _ocr_words(png, W, H)
    if not words:
        return []

    score_words = [w for w in words if "分" in w["text"]]

    def row_edges(w):
        """该题号所在行附近的内容左右缘（不用整栏最小值，否则页脚的
        x=10 噪声会把基准拉到最左，让真实题号 x=203 被判成偏离左缘）。

        取同一条 OCR 行（|Δy| <= 10px）里所有词块的 x 范围。
        """
        same_row = [o for o in words if abs(o["y"] - w["y"]) <= 10]
        if not same_row:
            return None
        xs = [o["x"] for o in same_row]
        return min(xs), max(xs + [o["x"] + o["w"] for o in same_row])

    anchors = []
    for w in words:
        text = w["text"].strip()
        if not _NUM_RE.match(text):
            continue
        if w["h"] > 30:
            continue

        is_right = w["x"] >= W * 0.5
        redge = row_edges(w)
        if redge is None:
            continue
        row_left, _row_right = redge

        # 条件 1：是本行的第一个词（题号在行首）
        # 允许 25px 容差，因为 OCR 的 x 有抖动
        if (w["x"] - row_left) > 25:
            continue

        # 条件 2：同行附近有分值词，或右侧有填涂格/答题内容
        near_score = any(abs(w["y"] - s["y"]) <= 25 for s in score_words)
        has_content = False
        try:
            import numpy as np

            arr = np.asarray(gray)
            y0 = max(0, int(w["y"]) - 2)
            y1 = min(H, int(w["y"] + w["h"]) + 2)
            x0 = min(W - 1, int(w["x"] + w["w"]))
            x1 = min(W, x0 + 120)
            if x1 > x0 and y1 > y0:
                has_content = (arr[y0:y1, x0:x1] < 200).sum() >= 20
        except Exception:
            has_content = False

        if not (near_score or has_content):
            continue

        anchors.append({
            "text": text,
            "x_permille": round(w["x"] / W * 1000, 1),
            "y_permille": round(w["y"] / H * 1000, 1),
            "near_score": near_score,
        })

    # 条件 3：同一 y（±8px）去重
    anchors.sort(key=lambda a: a["y_permille"])
    dedup = []
    for a in anchors:
        if dedup and abs(a["y_permille"] - dedup[-1]["y_permille"]) <= (8 / H * 1000):
            continue
        dedup.append(a)
    return dedup


def missing_number_anchors(areas, gray, dpi: int) -> list[dict] | None:
    """返回「题号未被任何框包含」的锚点列表。

    None 表示 OCR 不可用或无锚点（调用方应退回其它判据）。
    """
    anchors = find_number_anchors(gray, dpi)
    if not anchors:
        return None

    missed = []
    for a in anchors:
        ax = a["x_permille"]
        ay = a["y_permille"]
        covered = False
        for area in areas:
            l, t, r, b = area.bbox
            # 题号只要求纵向被覆盖、横向框的左边缘在其左侧附近即可
            if t <= ay <= b and l <= ax + 5:
                covered = True
                break
        if not covered:
            missed.append(a)
    return missed
