"""构建单个 exe。用法：python build_exe.py

生成 web/favicon.ico → 调 PyInstaller 打 onefile → 输出到 dist/阅卷工坊.exe。
自绘图标，不借用任何第三方软件素材。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.config import APP_CREDIT, APP_VERSION

ROOT = Path(__file__).resolve().parent


def _runtime_tmpdir() -> str:
    """onefile 解压目录。

    不能用 "."（会解压到 exe 所在目录，污染用户文件夹），也不能依赖 %TEMP%
    （被其它残留占满时启动失败）。这里用用户本地应用数据目录下的专属子目录。
    """
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    target = base / "GradingWorkshop" / "rt"
    target.mkdir(parents=True, exist_ok=True)
    return str(target)


def make_icon(path: Path) -> None:
    from PIL import Image, ImageDraw

    size = 256
    tile = Image.new("RGBA", (size, size))
    paint = ImageDraw.Draw(tile)
    top, bottom = (37, 83, 189), (20, 39, 64)
    for y in range(size):
        color = tuple(round(a + (b - a) * y / (size - 1)) for a, b in zip(top, bottom))
        paint.line((0, y, size - 1, y), fill=(*color, 255))
    mask = Image.new("L", tile.size)
    ImageDraw.Draw(mask).rounded_rectangle((6, 6, 249, 249), radius=57, fill=255)
    tile.putalpha(mask)
    paint.arc((8, 8, 247, 247), 193, 256, fill="#7aafff", width=4)

    back = Image.new("RGBA", tile.size)
    ImageDraw.Draw(back).rounded_rectangle((85, 64, 200, 205), radius=15, fill="#91c5ff")
    tile.alpha_composite(back.rotate(-11, Image.Resampling.BICUBIC, center=(137, 135)))

    paper = Image.new("RGBA", tile.size)
    paint = ImageDraw.Draw(paper)
    paint.rounded_rectangle((53, 45, 178, 199), radius=15, fill="#f7faff")
    paint.rounded_rectangle((75, 70, 130, 81), radius=5, fill="#a5bbdf")
    paint.rounded_rectangle((75, 88, 112, 98), radius=5, fill="#c4d4ee")
    check = [(81, 130), (106, 155), (152, 109)]
    check_color = "#2553bd"
    paint.line(check, width=17, fill=check_color, joint="curve")
    for x, y in check:
        paint.ellipse((x - 8, y - 8, x + 8, y + 8), fill=check_color)
    tile.alpha_composite(paper.rotate(9, Image.Resampling.BICUBIC, center=(115, 125)))

    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    tile.save(path, format="ICO", sizes=[(s, s) for s in sizes])
    print("icon ->", path)


def write_version_info(path: Path) -> None:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )

    version = tuple(int(piece) for piece in APP_VERSION.split(".")) + (0,)
    fields = {
        "FileDescription": "阅卷工坊",
        "ProductName": "阅卷工坊",
        "FileVersion": APP_VERSION,
        "ProductVersion": APP_VERSION,
        "LegalCopyright": APP_CREDIT,
        "OriginalFilename": "阅卷工坊.exe",
    }
    info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=version, prodvers=version),
        kids=[
            StringFileInfo([StringTable("080404b0", [StringStruct(key, value) for key, value in fields.items()])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
        ],
    )
    path.write_text(str(info), encoding="utf-8")


def build() -> None:
    import PyInstaller.__main__ as pyi

    icon = ROOT / "web/favicon.ico"
    make_icon(icon)
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    detector = ROOT / "build/ScoreButtons.exe"
    detector.parent.mkdir(exist_ok=True)
    version_info = detector.parent / "version_info.txt"
    write_version_info(version_info)
    subprocess.run([str(framework / "csc.exe"), "/nologo", "/optimize+", f"/out:{detector}",
                    *[f"/r:{framework / 'WPF' / lib}" for lib in
                      ("WindowsBase.dll", "UIAutomationTypes.dll", "UIAutomationClient.dll")],
                    str(ROOT / "app/ScoreButtons.cs")], check=True)

    args = [
        str(ROOT / "desktop.py"),
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--clean",
        f"--name=阅卷工坊",
        f"--icon={icon}",
        f"--version-file={version_info}",
        # onefile 启动时 bootloader 要先把自己解压到临时目录，这一步发生在
        # Python 代码之前，所以清理逻辑不能放在 desktop.py 里。
        # 默认会解压到 %TEMP%\_MEIxxxxx；若上次被强杀留下同名残留、或 TEMP
        # 不可用，bootloader 直接报 "Could not create temporary directory"
        # 并以 -1 静默退出（windowed 模式下用户只看到一个错误框）。
        # 固定到用户专属目录，减少与其它 onefile 程序的冲突。
        f"--runtime-tmpdir={_runtime_tmpdir()}",
        f"--add-data={ROOT / 'web'};web",
        f"--add-data={ROOT / 'app/card_ocr.ps1'};app",
        # 内嵌 WorkBuddy Hub：Python 包与静态管理台一起打包
        f"--add-data={ROOT / 'hub'};hub",
        f"--add-binary={detector};.",
        "--hidden-import=multipart",
        "--hidden-import=python_multipart",
        "--hidden-import=email.mime.multipart",
        "--hidden-import=qrcode",
        "--hidden-import=qrcode.image.pil",
        "--hidden-import=hub.api",
        "--hidden-import=hub.service",
        "--hidden-import=hub.providers",
        "--hidden-import=hub.store",
        "--hidden-import=hub.security",
        "--hidden-import=hub.streaming",
        "--hidden-import=hub.protocols",
        "--hidden-import=hub.concurrency",
        "--hidden-import=hub.vendor.anthropic_adapter",
        "--hidden-import=hub.vendor.responses_adapter",
        "--collect-submodules=cryptography",
        "--hidden-import=uvicorn.lifespan.on",
        "--hidden-import=uvicorn.lifespan.off",
        "--hidden-import=uvicorn.protocols.http.h11_impl",
        "--hidden-import=uvicorn.protocols.http.httptools_impl",
        "--hidden-import=uvicorn.protocols.websockets.wsproto_impl",
        "--hidden-import=uvicorn.protocols.websockets.websockets_impl",
        "--hidden-import=uvicorn.workers",
        "--collect-submodules=pyautogui",
        "--collect-all=pymupdf",
        "--exclude-module=opencv-python",
        "--exclude-module=pandas",
        "--exclude-module=matplotlib",
        "--exclude-module=scipy",
        "--exclude-module=tkinter",
        f"--distpath={ROOT / 'dist'}",
        f"--workpath={ROOT / 'build'}",
        f"--specpath={ROOT / 'build'}",
    ]
    print("PyInstaller args ready")
    pyi.run(args)


if __name__ == "__main__":
    build()
