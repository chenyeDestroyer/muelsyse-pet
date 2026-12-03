"""基础中文字体配置，便于每位用户选择自己的界面字体。"""

import os
from pathlib import Path
from PySide6.QtGui import QFont, QFontDatabase
from dotenv import load_dotenv
from pet_config import PROJECT_DIR


def configure_ui_font(app):
    load_dotenv(PROJECT_DIR / '.env', override=False)
    # 部分无界面测试环境不会自动枚举 Windows 字体。
    if os.name == 'nt' and (not QFontDatabase.families() or os.getenv('QT_QPA_PLATFORM') == 'offscreen'):
        # 离屏模式同时加载正常/粗体和代码字体，避免中文强调与英文回退到不同字重。
        directory = Path(os.getenv('WINDIR', 'C:/Windows')) / 'Fonts'
        for filename in ('msyh.ttc', 'msyhbd.ttc', 'consola.ttf', 'consolab.ttf'):
            font_file = directory / filename
            if font_file.is_file():
                QFontDatabase.addApplicationFont(str(font_file))
    family = os.getenv('PET_UI_FONT_FAMILY', '').strip() or ('Microsoft YaHei' if os.name == 'nt' else 'sans-serif')
    app.setFont(QFont(family, 10))
