"""Native application shell for the existing views; authenticated local assets + RPC.

The shell owns windows/download dialogs. Business work remains in AppRuntime.
"""
import hashlib
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QUrl, QStandardPaths, QByteArray, QObject
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QMainWindow, QToolBar, QFileDialog, QMessageBox
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineUrlRequestInterceptor, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView


def configure_web_rendering():
    """Call before QApplication. Windows text-heavy views use Chromium software compositing."""
    mode=os.getenv('PET_DESKTOP_RENDERER','software' if sys.platform=='win32' else 'auto').strip().lower()
    if mode not in ('auto','software'):
        raise ValueError('PET_DESKTOP_RENDERER 只支持 auto 或 software')
    if mode=='software':
        flags=os.getenv('QTWEBENGINE_CHROMIUM_FLAGS','')
        if '--disable-gpu' not in flags.split():
            os.environ['QTWEBENGINE_CHROMIUM_FLAGS']=(flags+' --disable-gpu').strip()
    return mode


def instance_name(root):
    return 'muelsyse-app-' + hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:20]


def activate_existing(root):
    """Input project root; return whether the existing native application accepted focus."""
    socket = QLocalSocket()
    socket.connectToServer(instance_name(root))
    if not socket.waitForConnected(700):return False
    socket.write(b'activate\n');socket.flush();socket.waitForBytesWritten(700)
    socket.disconnectFromServer()
    return True


class LocalAssets(QWebEngineUrlRequestInterceptor):
    def __init__(self, origin, token, parent):
        super().__init__(parent)
        self.origin, self.token = origin.rstrip('/'), token

    def interceptRequest(self, info):
        url=info.requestUrl()
        origin=f'{url.scheme()}://{url.host()}:{url.port()}'
        if origin==self.origin:
            # The token bootstraps this off-the-record application profile; never added to external sites.
            info.setHttpHeader(QByteArray(b'X-Pet-Desktop'), QByteArray(self.token.encode()))
        elif url.scheme() in ('http','https','ws','wss') and f'http://{url.host()}:{url.port()}'!=self.origin:
            info.block(True)


class ApplicationPage(QWebEnginePage):
    def __init__(self, owner, window):
        super().__init__(owner.profile, window)
        self.owner = owner
        self.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)

    def acceptNavigationRequest(self, url, kind, main_frame):
        if url.scheme() in ('blob','about','data'):return True
        parsed=urlsplit(url.toString())
        if parsed.scheme=='http' and parsed.netloc==urlsplit(self.owner.url).netloc:return True
        if main_frame and kind==QWebEnginePage.NavigationType.NavigationTypeLinkClicked and url.scheme() in ('http','https'):
            QDesktopServices.openUrl(url)  # Explicit user-selected source links open in the user's browser.
        return False

    def createWindow(self, _kind):
        return self.owner.new_window().view.page()


class ApplicationWindow(QMainWindow):
    def __init__(self, owner):
        super().__init__()
        self.owner=owner
        self.setWindowTitle('缪缪 · 学习陪伴')
        self.resize(1240,840)
        self.view=QWebEngineView(self)
        self.view.setPage(ApplicationPage(owner,self))
        self.setCentralWidget(self.view)
        toolbar=QToolBar('应用导航',self);toolbar.setMovable(False);self.addToolBar(toolbar)
        actions = [('返回',self.view.back),('刷新',self.view.reload),('首页',lambda:self.open('/'))]
        if owner.workspace_pages:
            actions += [('学习',lambda:self.open('/study.html')),('资料与运行',self.show_workbench)]
        for label, action in actions:
            item=QAction(label,self);item.triggered.connect(action);toolbar.addAction(item)
        if owner.evaluation:
            item=QAction('Harbor 评测指南',self);item.triggered.connect(owner.evaluation);toolbar.addAction(item)
        self.view.titleChanged.connect(lambda title:self.setWindowTitle((title or '缪缪')+' · 应用'))
        self.view.loadFinished.connect(self.loaded)

    def loaded(self, success):
        self.statusBar().showMessage('已连接本地应用服务 · WebSocket / JSON-RPC 2.0' if success else '界面加载失败，请检查本机服务',6000)

    def show_workbench(self):
        if self.view.url().path() in ('', '/', '/index.html'):
            self.view.page().runJavaScript(
                "window.dispatchEvent(new CustomEvent('pet-app-navigation',{detail:{page:'trace'}}))")
        else:
            self.open('/?view=trace')

    def open(self, path='/'):
        self.view.load(QUrl(self.owner.url.rstrip('/')+path))
        self.showNormal();self.raise_();self.activateWindow()

    def closeEvent(self,event):
        # Primary shell stays available while its desktop pet owns the process lifetime.
        if self.owner.keep_alive and not self.owner.closing:
            event.ignore();self.hide()
        else:super().closeEvent(event)


class ApplicationHost(QObject):
    def __init__(self, url, token, *, root=None, keep_alive=True, evaluation=None, workspace_pages=True):
        super().__init__()
        self.url,self.token=url,token
        self.keep_alive,self.evaluation,self.closing=keep_alive,evaluation,False
        self.workspace_pages=workspace_pages
        self.windows=[]
        self.profile=QWebEngineProfile(self)  # Ephemeral cookie/profile, isolated from external browsers.
        self.interceptor=LocalAssets(url,token,self.profile)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.profile.downloadRequested.connect(self.download)
        self.server=None
        if root:
            self.server=QLocalServer(self)
            if not self.server.listen(instance_name(root)):
                QLocalServer.removeServer(instance_name(root))
                self.server.listen(instance_name(root))
            self.server.newConnection.connect(self.activation)
        self.primary=self.new_window()

    def new_window(self):
        window=ApplicationWindow(self);self.windows.append(window);window.show();return window

    def open(self, url=None):
        value=url or self.url
        if not value.startswith(self.url):value=self.url
        self.primary.view.load(QUrl(value))
        self.primary.showNormal();self.primary.raise_();self.primary.activateWindow()

    def activation(self):
        connection=self.server.nextPendingConnection()
        self.primary.showNormal();self.primary.raise_();self.primary.activateWindow()
        connection.disconnectFromServer();connection.deleteLater()

    def download(self, item):
        name=Path(item.suggestedFileName().replace('\\','/')).name or '交付文件'
        directory=QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        target,_=QFileDialog.getSaveFileName(self.primary,'保存交付文件',str(Path(directory)/name))
        if not target:item.cancel();return
        path=Path(target)
        item.setDownloadDirectory(str(path.parent));item.setDownloadFileName(path.name);item.accept()

    def close(self):
        self.closing=True
        for window in self.windows:
            window.close()
        if self.server:self.server.close()


def run_standalone(url,token,*,workspace_pages=False):
    """Run an already-started local service in its own application window."""
    import sys
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:configure_web_rendering()
    app=QApplication.instance() or QApplication(sys.argv[:1])
    host=ApplicationHost(url,token,keep_alive=False,workspace_pages=workspace_pages)
    host.open();app.aboutToQuit.connect(host.close)
    return app.exec()
