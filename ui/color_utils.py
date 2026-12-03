"""把 .env 中的人读颜色字符串转换为 QColor。"""

import re

from PySide6.QtGui import QColor


def parse_color(value, default):
    """支持 #RRGGBB、颜色名和 rgba(r,g,b,a)/rgb(r,g,b) 写法。"""
    text = str(value or "").strip()
    match = re.fullmatch(
        r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([0-9]*\.?[0-9]+)\s*)?\)",
        text,
        re.I,
    )
    if match:
        color = QColor(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if match.group(4):
            alpha = float(match.group(4))
            color.setAlpha(max(0, min(255, int(alpha * 255 if alpha <= 1 else alpha))))
        return color
    color = QColor(text) if text else QColor()
    return color if color.isValid() else QColor(default)
