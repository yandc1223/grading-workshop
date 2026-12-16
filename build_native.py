"""Windows: python build_native.py → dist/阅卷工坊.exe (PyInstaller onefile)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = '阅卷工坊'
HIDDEN = (
    'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickControls2',
    'PySide6.QtWidgets', 'PySide6.QtNetwork',
    'multipart', 'python_multipart', 'email.mime.multipart', 'qrcode.image.pil',
    'hub.api', 'hub.service', 'hub.providers', 'hub.store', 'hub.security',
    'hub.streaming', 'hub.protocols', 'hub.concurrency',
    'hub.vendor.anthropic_adapter', 'hub.vendor.responses_adapter',
    'uvicorn.lifespan.on', 'uvicorn.lifespan.off', 'uvicorn.protocols.http.h11_impl',
)
EXCLUDE = ('webview', 'webbrowser', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
           'PySide6.QtWebEngineQuick', 'PySide6.QtWebView', 'PyQt5', 'PyQt6',
           'pandas', 'matplotlib', 'scipy', 'tkinter')


def write_version(path: Path) -> None:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )
    # Importing config creates the runtime data directories. Keep these outside the source tree.
    os.environ['GRADER_DATA_DIR'] = str(path.parent / 'config-scratch')
    from app.config import APP_VERSION, APP_CREDIT
    version = tuple(map(int, APP_VERSION.split('.'))) + (0,)
    fields = dict(FileDescription=NAME, ProductName=NAME, FileVersion=APP_VERSION,
                  ProductVersion=APP_VERSION, LegalCopyright=APP_CREDIT, OriginalFilename=NAME + '.exe')
    info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=version, prodvers=version),
        kids=[StringFileInfo([StringTable('080404b0', [StringStruct(k, v) for k, v in fields.items()])]),
              VarFileInfo([VarStruct('Translation', [0x0804, 1200])])],
    )
    path.write_text(str(info), encoding='utf-8')


def verify(exe: Path, resources: list[str]) -> None:
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(exe))
    files = {name.replace('\\', '/').lower() for name in archive.toc}
    forbidden = [p for p in files if p.endswith(('.html', '.htm', '.db', '.sqlite', '.sqlite3'))
                 or p.startswith(('web/', 'hub/web/', 'data/', 'app/data/', 'hub/data/'))
                 or any(s in p for s in ('webengine', 'webview', 'chrome.exe', 'msedge.exe'))]
    modules = archive.open_embedded_archive('PYZ.pyz').toc
    missing = [p for p in resources if p.lower() not in files]
    # Pure Python imports live in PYZ; PySide's compiled bindings are separate extensions.
    missing += [m for m in HIDDEN if m not in modules and m.lower().replace('.', '/') + '.pyd' not in files]
    for plugin in ('QtQuick/Controls/Basic', 'QtQuick/Layouts', 'QtQuick/Dialogs', 'QtQuick/Effects'):
        if f'pyside6/qml/{plugin.lower()}/qmldir' not in files:
            missing.append(plugin)
    if forbidden or missing:
        raise RuntimeError(f'Unexpected files: {forbidden}; missing: {missing}')
    # CI runners may use a non-UTF-8 console; the filename contains Chinese characters.
    safe_name = exe.name.encode('ascii', 'backslashreplace').decode('ascii')
    print(f'Verified {safe_name} ({exe.stat().st_size / 2**20:.1f} MiB)')


def build(entry: Path = ROOT / 'main.py', qml: Path = ROOT / 'qml', output: Path = ROOT) -> None:
    import PyInstaller.__main__ as pyi
    work = output / 'build'
    work.mkdir(parents=True, exist_ok=True)
    # Do not clean a shared PyInstaller cache or embed a build-machine user profile path.
    os.environ['PYINSTALLER_CONFIG_DIR'] = str(work / 'pyi-cache')
    icon = ROOT / 'favicon.ico'
    detector = work / 'ScoreButtons.exe'
    version = work / 'version_info.txt'
    assets = [(icon, '.'), (ROOT / 'app/card_ocr.ps1', 'app')]
    assets.extend((path, 'hub/vendor') for path in (ROOT / 'hub/vendor').glob('LICENSE*'))
    for path in sorted(qml.rglob('*')):
        if path.is_file() and path.suffix.lower() in ('.qml', '.js', '.mjs', '.svg', '.png', '.jpg', '.ttf'):
            rel = path.relative_to(qml)
            if 'data' not in [part.lower() for part in rel.parts]:
                assets.append((path, (Path('qml') / rel.parent).as_posix()))
    for path in (entry, qml / 'Main.qml', *(src for src, _ in assets)):
        if not path.is_file():
            raise FileNotFoundError(path)
    write_version(version)
    framework = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319'
    subprocess.run([str(framework / 'csc.exe'), '/nologo', '/optimize+', f'/out:{detector}',
                    *[f"/r:{framework / 'WPF' / lib}" for lib in
                      ('WindowsBase.dll', 'UIAutomationTypes.dll', 'UIAutomationClient.dll')],
                    str(ROOT / 'app/ScoreButtons.cs')], check=True)
    pyi.run([
        str(entry), '--onefile', '--windowed', '--clean', '--noconfirm', '--noupx',
        f'--name={NAME}', f'--icon={icon}', f'--version-file={version}', f'--paths={ROOT}',
        '--runtime-tmpdir=%LOCALAPPDATA%/GradingWorkshop/rt',
        *(f'--add-data={src};{dest}' for src, dest in assets), f'--add-binary={detector};.',
        *(f'--hidden-import={mod}' for mod in HIDDEN),
        *(f'--exclude-module={mod}' for mod in EXCLUDE),
        '--collect-submodules=pyautogui', '--collect-all=pymupdf',
        f'--distpath={output / "dist"}', f'--workpath={work}', f'--specpath={work}',
    ])
    verify(output / 'dist' / (NAME + '.exe'), ['ScoreButtons.exe', *(
        (Path(dest) / src.name).as_posix() for src, dest in assets)])


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    build()
