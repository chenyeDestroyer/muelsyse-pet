"""聊天界面颜色与间距集中管理，后续可在这里调整主题。"""

CHAT_STYLE = '''
QDialog#chatWindow { background: #ffffff; color: #25282e; }
QWidget#sessionSidebar { background: #f7f9fc; border-right: 1px solid #e9edf3; }
QLabel#sessionHeading { color: #53667e; font-size: 13px; font-weight: 600; }
QListWidget#sessionList { background: transparent; border: none; color: #566173; outline: none; font-size: 12px; }
QListWidget#sessionList::item { padding: 12px 9px; margin-bottom: 5px; border-radius: 9px; }
QListWidget#sessionList::item:selected { background: #e8effb; color: #3668a8; }
QListWidget#sessionList::item:hover { background: #eef2f8; }
QWidget#sessionSidebar QPushButton { background: #ffffff; border: 1px solid #e3e9f1; border-radius: 9px; padding: 9px; color: #526780; font-size: 12px; }
QWidget#sessionSidebar QPushButton:disabled { color: #a9b2bf; }
QPushButton#sessionToggle { background: transparent; border: none; color: #8391a4; padding: 5px; }
QWidget#chatHeader { background: #ffffff; border-bottom: 1px solid #eef0f2; }
QLabel#chatTitle { color: #22262c; font-size: 18px; font-weight: 600; }
QLabel#chatSubtitle { color: #969ca5; font-size: 11px; }
QLabel#chatStatus { color: #638779; font-size: 12px; }
QScrollArea#messageHistory, QWidget#messageCanvas, QWidget#messageColumn { background: #ffffff; border: none; }
QFrame#userCard { background: #eaf3ff; border: none; border-radius: 20px; }
QFrame#assistantCard { background: transparent; border: none; }
QFrame#systemCard { background: #fff5ef; border: 1px solid #f3e4d8; border-radius: 12px; }
QLabel#messageCaption { color: #969ca5; font-size: 11px; }
QLabel#systemCaption { color: #a77959; font-size: 11px; }
QTextBrowser#messageText { background: transparent; border: none; color: #292d34; padding: 0; }
QScrollArea#questionTimeline, QWidget#timelineCanvas { background: #ffffff; border: none; }
QLabel#timelineTitle { color: #a3aab3; font-size: 10px; }
QPushButton#timelineEntry { color: #b0b7c0; background: transparent; border: none; border-radius: 7px; text-align: left; font-size: 10px; padding-left: 7px; }
QPushButton#timelineEntry:hover { color: #53677f; background: #f4f7fb; }
QPushButton#timelineEntry:checked { color: #4284e9; background: #edf4ff; }
QFrame#composer { background: #ffffff; border: 1px solid #e5e8ed; border-radius: 20px; }
QPlainTextEdit#chatInput { background: transparent; color: #292d34; border: none; font-size: 14px; }
QLabel#inputHint { color: #9ba2ac; font-size: 10px; }
QPushButton#sendButton { background: #4088f7; color: white; border: none; border-radius: 17px; font-size: 20px; font-weight: 600; }
QPushButton#sendButton:hover { background: #2f76e5; }
QPushButton#sendButton:disabled { background: #cbdaf0; color: white; }
QPushButton#copyButton, QPushButton#bottomButton { border: 1px solid #e8ebef; border-radius: 12px; padding: 6px 12px; background: #ffffff; color: #77818d; font-size: 11px; }
QPushButton#copyButton:hover, QPushButton#bottomButton:hover { background: #f5f8fc; color: #3c6da9; }
QPushButton#copyButton:disabled { color: #c0c5cd; border-color: #f2f3f5; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #dce1e7; min-height: 28px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #bdc5d0; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { color: #3a414b; background: #ffffff; border: 1px solid #dbe2ec; padding: 8px; }
'''

DOCUMENT_STYLE = '''
p { margin-top: 0; margin-bottom: 12px; line-height: 145%; }
h1, h2, h3 { color: #252a32; margin-top: 18px; margin-bottom: 10px; }
h1 { font-size: 17pt; font-weight: 600; }
h2 { font-size: 15pt; font-weight: 600; }
h3 { font-size: 12pt; font-weight: 600; }
pre { background-color: #f3f5f7; padding: 12px; white-space: pre-wrap; }
code { background-color: #f1f3f6; }
blockquote { color: #707987; margin-left: 18px; }
table { border-collapse: collapse; margin-top: 10px; margin-bottom: 12px; }
td, th { border: 1px solid #e4e8ee; padding: 8px; }
a { color: #397fdf; }
'''
