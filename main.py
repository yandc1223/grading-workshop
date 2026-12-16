"""Native Qt Quick shell. The UI talks only to the bundled local API."""
import base64
import io
import json
import mimetypes
import os
import queue
import socket
import sys
import tempfile
import threading
import traceback
from contextlib import ExitStack
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal, Slot, QTimer, QBuffer, QIODevice, QSettings
from PySide6.QtGui import QIcon, QGuiApplication
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuickControls2 import QQuickStyle

ROOT = Path(__file__).resolve().parent
QML = ROOT / 'qml'


class Backend(QObject):
    finished = Signal(int, bool, str)
    fatal = Signal(str)

    def __init__(self):
        super().__init__()
        self.socket = socket.socket()
        port = int(os.environ.setdefault('GRADER_PORT', '18765'))
        self.socket.bind(('127.0.0.1', port))
        self.socket.listen(128)
        self.origin = f'http://127.0.0.1:{self.socket.getsockname()[1]}'
        os.environ['GRADER_PORT'] = str(self.socket.getsockname()[1])
        self.jobs = queue.Queue()
        self.server = None
        self.stopping = False
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self):
        try:
            import uvicorn
            from app.main import app
            self.server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False,
                ws='none', http='h11', timeout_graceful_shutdown=3))
            if self.stopping:
                return
            for _ in range(8):
                threading.Thread(target=self.worker, daemon=True).start()
            self.server.run(sockets=[self.socket])
        except BaseException:
            self.fatal.emit(traceback.format_exc())

    def stop(self):
        self.stopping = True
        if self.server:
            self.server.should_exit = True
        self.thread.join(6)

    @Slot(int, str, str, str, str)
    def request(self, key, method, path, body, files):
        self.jobs.put((key, method, path, body, files, None))

    @Slot(int, str, str)
    def download(self, key, path, name):
        dest, _ = QFileDialog.getSaveFileName(None, '保存报告', Path(name).name)
        if dest:
            self.jobs.put((key, 'GET', path, 'null', '', dest))
        else:
            self.finished.emit(key, True, 'null')

    def worker(self):
        import httpx
        with httpx.Client(trust_env=False, timeout=900) as client:
            while not self.stopping:
                key, method, path, body, files, dest = self.jobs.get()
                try:
                    if not path.startswith('/api/'):
                        raise ValueError('无效接口路径')
                    with ExitStack() as stack:
                        args = {}
                        data = json.loads(body)
                        if files:
                            parts = []
                            for field, paths in json.loads(files).items():
                                for value in paths if isinstance(paths, list) else [paths]:
                                    file = Path(self.local(value))
                                    stream = stack.enter_context(file.open('rb'))
                                    parts.append((field, (file.name, stream, mimetypes.guess_type(file.name)[0] or 'application/octet-stream')))
                            args.update(data=data, files=parts)
                        elif data is not None:
                            args['json'] = data
                        response = client.request(method, self.origin + path, **args)
                    if not response.is_success:
                        try:
                            msg = response.json().get('detail', response.text)
                        except ValueError:
                            msg = response.text
                        raise ValueError(str(msg)[:500] or f'请求失败 {response.status_code}')
                    if dest:
                        from PySide6.QtCore import QSaveFile
                        output = QSaveFile(dest)
                        if not output.open(QIODevice.WriteOnly) or output.write(response.content) != len(response.content) or not output.commit():
                            raise OSError(output.errorString())
                        result = dest
                    elif 'ndjson' in response.headers.get('content-type', ''):
                        result = json.loads(response.text.strip().splitlines()[-1])
                    elif response.headers.get('content-type','').startswith('image/'):
                        result = 'data:' + response.headers['content-type'] + ';base64,' + base64.b64encode(response.content).decode()
                    else:
                        result = response.json() if response.content else None
                    self.finished.emit(key, True, json.dumps(result, ensure_ascii=False))
                except Exception as exc:
                    self.finished.emit(key, False, str(exc) or '操作未完成')

    @Slot(str, result=str)
    def local(self, value):
        return QUrl(value).toLocalFile() if value.startswith('file:') else value

    @Slot(str, result=str)
    def ruleImage(self, url):
        from PIL import Image, ImageOps
        try:
            if not url:
                image = QGuiApplication.clipboard().image()
                if image.isNull():
                    return '剪贴板中没有图片'
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                image.save(buf, 'PNG')
                source = io.BytesIO(bytes(buf.data()))
            elif url.startswith('data:image/'):
                source = io.BytesIO(base64.b64decode(url.split(',', 1)[1]))
            else:
                source = self.local(url)
            with Image.open(source) as original:
                photo = ImageOps.exif_transpose(original)
                photo.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                flat = Image.new('RGB', photo.size, 'white')
                photo = photo.convert('RGBA')
                flat.paste(photo, mask=photo.getchannel('A'))
                out = io.BytesIO()
                flat.save(out, 'JPEG', quality=90)
                return 'data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode()
        except Exception as exc:
            return f'图片读取失败：{exc}'


def main():
    checking = '--check-native' in sys.argv
    if checking:
        sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        os.environ.update(GRADER_DATA_DIR=sandbox.name, GRADER_PORT='0', QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, sandbox.name)
    QQuickStyle.setStyle('Basic')
    app = QApplication(sys.argv)
    app.setOrganizationName('GradingWorkshop')
    app.setApplicationName('阅卷工坊 4')
    app.setWindowIcon(QIcon(str(ROOT / 'favicon.ico')))
    try:
        backend = Backend()
    except OSError as exc:
        QMessageBox.warning(None, '阅卷工坊', f'无法启动本地服务，请检查是否已打开新版阅卷工坊。\n{exc}')
        return 1
    def fatal(message):
        if not checking:
            QMessageBox.critical(None, '启动失败', message[-1200:])
        app.exit(1)
    backend.fatal.connect(fatal)
    backend.thread.start()
    engine = QQmlApplicationEngine()
    ctx = engine.rootContext()
    ctx.setContextProperty('backend', backend)
    ctx.setContextProperty('origin', backend.origin)
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML / 'State.qml')))
    state = component.create()
    if state is None:
        raise RuntimeError(component.errorString())
    ctx.setContextProperty('ui', state)
    engine.load(QUrl.fromLocalFile(str(QML / 'Main.qml')))
    if not engine.rootObjects():
        return 2
    if checking:
        # Exercise the frozen resources and real bridge, never a teacher's files.
        window = engine.rootObjects()[0]
        window.resize(1152, 760)
        def find(item, name):
            if item.objectName() == name:
                return item
            for child in item.childItems():
                match = find(child, name)
                if match is not None:
                    return match
        def verify_page(n):
            pane = find(window.contentItem(), 'pane'+str(n))
            if pane is None or pane.property('item') is None or window.grabWindow().isNull():
                app.exit(10+n)
            elif n < 3:
                state.setProperty('page', n+1)
                QTimer.singleShot(1200, lambda: verify_page(n+1))
            else:
                backend.request(-1, 'GET', '/api/hub/status', 'null', '')
        def check_hub(key, ok, data):
            if key == -1:
                app.exit(0 if ok and json.loads(data).get('available') else 15)
        backend.finished.connect(check_hub)
        QTimer.singleShot(3000, lambda: verify_page(0))
        QTimer.singleShot(30000, lambda: app.exit(16))
    try:
        return app.exec()
    finally:
        backend.stop()


if __name__ == '__main__':
    sys.exit(main())
