"""Pixel probes shared by the screen and QWidget captures in the native reader test."""
import ctypes
from ctypes import wintypes
import os
import sys

from PySide6.QtCore import QPoint, QRect, QSize


MARKER_JS = """(() => {
    const title = document.querySelector('.ci-header h2');
    title.style.position = 'relative';
    const marker = document.createElement('i');
    marker.id = 'reader-frame-marker';
    Object.assign(marker.style, {position:'absolute', width:'8px', height:'8px',
        left:'-12px', top:'0', pointerEvents:'none'});
    title.append(marker);
    return true;
})()"""

GEOMETRY_JS = """(() => {
    const p = document.querySelector('.ci-source-card:last-child pre');
    const body = p.getBoundingClientRect();
    const range = document.createRange();
    const marker = document.querySelector('#reader-frame-marker');
    range.selectNodeContents(document.querySelector('.ci-header h2'));
    range.setEndBefore(marker);
    const t = range.getBoundingClientRect();
    const m = marker.getBoundingClientRect();
    const underlay = document.querySelector('#paint-sentinel').getBoundingClientRect();
    const x = body.x+5, y = body.y+5;
    return {modal:document.querySelector('#context-inspector').matches(':modal'),
        text_present:!!p.textContent, source:[x,y],
        underlay_at_source:underlay.left<=x && x<underlay.right && underlay.top<=y && y<underlay.bottom,
        title:[t.x,t.y,t.width,t.height], marker:[m.x+m.width/2,m.y+m.height/2]};
})()"""


def sample_image(image, offset, zoom, geometry):
    dpr = image.devicePixelRatio()

    def point(x, y):
        return QPoint(int((offset.x() + x * zoom) * dpr), int((offset.y() + y * zoom) * dpr))

    x, y, w, h = geometry['title']
    title = QRect(point(x, y), QSize(int(w * zoom * dpr), int(h * zoom * dpr)))
    source = point(*geometry['source'])
    marker = point(*geometry['marker'])
    if not all((image.rect().contains(title), image.rect().contains(source), image.rect().contains(marker))):
        raise AssertionError(f'Qt pixel probes outside {image.size()}: {title}, {source}, {marker}')
    crop = image.copy(title)
    dark = sum(max(crop.pixelColor(x, y).getRgb()[:3]) < 160
               for x in range(0, crop.width(), 2) for y in range(0, crop.height(), 2))
    color = image.pixelColor(source)
    return {
        'background_leak': color.red() > 220 and color.blue() > 220 and color.green() < 90,
        'pixel': color.name(), 'title_dark_pixels': dark, 'marker': image.pixelColor(marker).name(),
        'size': [image.width(), image.height()], 'dpr': dpr, 'title_rect': list(title.getRect()),
    }


def desktop_image(primary):
    # HWND captures can return a backing surface that differs from the presented WebEngine layer.
    screen = primary.screen()
    origin = primary.mapToGlobal(QPoint()) - screen.geometry().topLeft()
    return screen.grabWindow(0, origin.x(), origin.y(), primary.width(), primary.height()).toImage()


def front_for_pixel_capture(primary, *overlays):
    """Order the test windows bottom-to-top without activating or recreating them."""
    if sys.platform != 'win32':
        for window in (primary,*overlays):
            window.raise_()
        return lambda: None
    user32 = ctypes.windll.user32
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    promoted = []
    def position(hwnd, insert_after):
        # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
        if not user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, 0x213):
            raise ctypes.WinError()
    def restore():
        for hwnd in reversed(promoted):
            position(hwnd,-2)  # HWND_NOTOPMOST
    try:
        for window in (primary,*overlays):
            hwnd = int(window.winId())
            was_topmost = user32.GetWindowLongW(hwnd,-20) & 0x8  # GWL_EXSTYLE, WS_EX_TOPMOST
            position(hwnd,-1)  # HWND_TOPMOST
            if not was_topmost:
                promoted.append(hwnd)
    except OSError:
        restore()
        raise
    return restore


def screen_owners(primary, offset, zoom, geometry):
    """Compare native top-level HWNDs at physical probe positions, without collecting window titles."""
    if sys.platform != 'win32':
        return {}
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    origin = wintypes.POINT()
    hwnd = int(primary.winId())
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        raise ctypes.WinError()
    x, y, w, h = geometry['title']
    points = dict(source=geometry['source'], title=[x+w/2, y+h/2], marker=geometry['marker'])
    owners = {}
    dpr = primary.devicePixelRatioF()
    for name, (x, y) in points.items():
        point = wintypes.POINT(origin.x + int((offset.x()+x*zoom)*dpr),
                               origin.y + int((offset.y()+y*zoom)*dpr))
        top = user32.WindowFromPoint(point)
        owners[name] = bool(top and user32.GetAncestor(top, 2) == hwnd)
    return owners


def marker_bounds(image, marker):
    from PySide6.QtGui import QColor, QBitmap, QRegion
    from PySide6.QtCore import Qt
    mask = image.createMaskFromColor(QColor(marker).rgb(), Qt.MaskMode.MaskOutColor)
    return list(QRegion(QBitmap.fromImage(mask)).boundingRect().getRect())


def native_window_state(primary, offset, zoom, geometry):
    if sys.platform != 'win32':
        return {}
    user32=ctypes.windll.user32
    hwnd=int(primary.winId())
    origin=wintypes.POINT()
    user32.ClientToScreen(hwnd,ctypes.byref(origin))
    xx,yy=geometry['marker']
    dpr=primary.devicePixelRatioF()
    at=wintypes.POINT(origin.x+int((offset.x()+xx*zoom)*dpr),
                      origin.y+int((offset.y()+yy*zoom)*dpr))
    top=user32.GetAncestor(user32.WindowFromPoint(at),2)
    def state(handle):
        rect=wintypes.RECT()
        user32.GetWindowRect(handle,ctypes.byref(rect))
        name=ctypes.create_unicode_buffer(160)
        user32.GetClassNameW(handle,name,len(name))
        pid=wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle,ctypes.byref(pid))
        cloaked=wintypes.DWORD()
        ctypes.windll.dwmapi.DwmGetWindowAttribute(handle,14,ctypes.byref(cloaked),ctypes.sizeof(cloaked))
        return {'own_process':pid.value==os.getpid(),'class':name.value,'visible':bool(user32.IsWindowVisible(handle)),
                'minimized':bool(user32.IsIconic(handle)),'topmost':bool(user32.GetWindowLongW(handle,-20)&8),
                'rect':[rect.left,rect.top,rect.right,rect.bottom],'cloaked':cloaked.value}
    return {'primary':state(hwnd),'at_marker':state(top),'physical_marker':[at.x,at.y],
            'physical_origin':[origin.x,origin.y]}
