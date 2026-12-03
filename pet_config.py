"""可独立配置的路径与气泡样式。业务模块不再包含某个用户的硬编码目录。"""

import os  # os.getenv 用来读取当前进程的环境变量配置。
from pathlib import Path  # Path 把文件路径包装为对象，提供拼接、读取、解析等方法。

from dotenv import load_dotenv  # 从 .env 读取配置并放入环境变量；是否覆盖已有值由 override 控制。

PROJECT_DIR = Path(__file__).resolve().parent  # __file__ 是当前模块文件路径；parent 取所在目录作为项目根目录。
_ENV_PATH = PROJECT_DIR / ".env"  # 拼出项目 .env 配置文件路径；下划线表示模块内部使用的约定。


def _load_env() -> None:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：无。
    # 返回：None。
    # 作用：把 .env 中尚未出现在进程环境中的配置加载进去；override=False 不覆盖已有值。
    """每次读取配置，便于测试以及之后接入配置界面。"""
    load_dotenv(_ENV_PATH, override=False)  # 读取 .env，但不覆盖进程中已有变量；因此不是无条件刷新已加载的值。


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：环境变量名 name、默认整数 default、上下界 minimum/maximum。
    # 返回：限制在范围内的整数，转换失败时返回 default。
    # 作用：为数字配置提供范围限制；默认值本身由调用者保证合理。
    try:  # 开始可能抛出异常的操作；对应 except 负责处理指定类型的失败。
        return max(minimum, min(maximum, int(os.getenv(name, str(default)))))  # 先取环境文本并转整数，再用 min/max 把数值夹到允许范围；缺配置用默认值。
    except (TypeError, ValueError):  # 配置无法转为整数时捕获异常，而不是让界面初始化直接崩溃。
        return default  # 返回调用者传入的默认值作为后备结果。


def _env_text(name: str, default: str = "") -> str:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：环境变量名 name、默认文字 default。
    # 返回：去掉两侧空白的配置字符串或默认值。
    # 作用：统一处理缺失和空白配置。
    return os.getenv(name, default).strip() or default  # 读取并清除首尾空白；缺失或清理后为空时返回默认文字。


def _env_flag(name: str, default: bool) -> bool:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：环境变量名 name、默认布尔值 default。
    # 返回：True 或 False。
    # 作用：将环境文字转换为功能开关，具体否定词见返回表达式。
    value = os.getenv(name, "")  # 取环境变量原始文本，缺失时用空字符串。
    if not value:  # 缺失或原始值为空时使用默认开关；纯空白字符串不在这个判断内。
        return default  # 返回调用者传入的默认值作为后备结果。
    return value.strip().lower() not in ("false", "0", "no", "off")  # 只有这些否定文本会得到 False，其余非空原始值按当前规则得到 True。


def get_notes_dir() -> Path:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：无。
    # 返回：笔记根目录的绝对 Path。
    # 作用：读取 PET_NOTES_DIR，未配置时使用项目 data/notes；只解析路径，不创建目录。
    _load_env()  # 先尝试加载 .env；已有环境变量优先，不强制覆盖。
    configured = os.getenv("PET_NOTES_DIR", "").strip()  # 读取用户配置的笔记目录，缺失时暂用空字符串。
    path = Path(configured).expanduser() if configured else PROJECT_DIR / "data" / "notes"  # 有配置则展开 ~ 用户目录，否则使用项目 data/notes。
    if not path.is_absolute():  # 判断是否为相对路径；相对配置统一从项目目录出发。
        path = PROJECT_DIR / path  # 给相对路径补上项目根目录，不依赖终端当前工作目录。
    return path.resolve()  # 返回规范化的绝对 Path；不在此创建或扫描目录。


def get_bubble_settings() -> dict:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：无。
    # 返回：气泡尺寸、打字速度、字体和颜色等配置字典。
    # 作用：集中加载与约束聊天气泡设置，不直接创建界面。
    """聊天气泡尺寸、计时与可自定义外观。"""
    _load_env()  # 先尝试加载 .env；已有环境变量优先，不强制覆盖。
    return {  # 构造并返回配置字典，键由使用这些配置的界面组件读取。
        "width": _bounded_int("PET_BUBBLE_WIDTH", 340, 220, 420),  # 聊天气泡宽度（像素）；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "preview_chars": _bounded_int("PET_BUBBLE_PREVIEW_CHARS", 100, 40, 160),  # 气泡预览字符数；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "dismiss_ms": _bounded_int("PET_BUBBLE_DISMISS_MS", 8000, 0, 60000),  # 自动消失计时配置（毫秒）；零值的具体行为由界面解释；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "chars_per_second": _bounded_int("PET_BUBBLE_CHARS_PER_SECOND", 10, 0, 60),  # 文字显示速度（每秒字符数）；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "animations": _env_flag("PET_UI_ANIMATIONS", True),  # 是否启用动画；第二个参数是默认开关值，环境字符串通过 _env_flag 转为布尔值。
        "font_family": _env_text("PET_BUBBLE_FONT_FAMILY", ""),  # 字体名称；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "font_size": _bounded_int("PET_BUBBLE_FONT_SIZE", 13, 9, 30),  # 字号；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        # 空白颜色由聊天气泡按当前主题解析，显式颜色继续作为用户覆盖项。
        "text_color": _env_text("PET_BUBBLE_TEXT_COLOR"),  # 文字颜色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "background_color": _env_text("PET_BUBBLE_BG_COLOR"),  # 背景颜色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "border_color": _env_text("PET_BUBBLE_BORDER_COLOR"),  # 边框颜色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "accent_color": _env_text("PET_BUBBLE_ACCENT_COLOR"),  # 强调色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "border_radius": _bounded_int("PET_BUBBLE_RADIUS", 26, 0, 32),  # 圆角大小；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "shadow": _bounded_int("PET_BUBBLE_SHADOW", 10, 0, 24),  # 阴影配置值；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
    }  # 结束上面跨行构造的列表/字典或函数调用，不是额外执行步骤。


def get_opening_greeting_settings() -> dict:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：无。
    # 返回：开场白开关、动画、延时和外观配置字典。
    # 作用：合并独立设置与气泡默认值；不在此调用开场白模型。
    """启动开场白总开关、卡片动画和独立外观。

    未单独填写的字体/颜色会继承聊天气泡配置；空颜色交给卡片跟随主题。
    """
    _load_env()  # 先尝试加载 .env；已有环境变量优先，不强制覆盖。
    bubble = get_bubble_settings()  # 先取普通气泡配置，开场白未单独设置的部分可继承它。
    return {  # 构造并返回配置字典，键由使用这些配置的界面组件读取。
        "enabled": _env_flag("PET_OPENING_GREETING_ENABLED", True),  # 是否启用开场白；第二个参数是默认开关值，环境字符串通过 _env_flag 转为布尔值。
        "animations": _env_flag("PET_OPENING_ANIMATIONS", bubble["animations"]),  # 是否启用动画；第二个参数是默认开关值，环境字符串通过 _env_flag 转为布尔值。
        "delay_ms": _bounded_int("PET_OPENING_GREETING_DELAY_MS", 1200, 0, 60000),  # 启动后延迟显示时间（毫秒）；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "typewriter_interval_ms": _bounded_int("PET_OPENING_TYPEWRITER_MS", 45, 0, 1000),  # 打字动画间隔（毫秒）；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "dismiss_ms": _bounded_int("PET_OPENING_DISMISS_MS", 12000, 0, 120000),  # 自动消失计时配置（毫秒）；零值的具体行为由界面解释；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "bubble_width": _bounded_int("PET_OPENING_BUBBLE_WIDTH", 340, 220, 700),  # 开场白卡片宽度（像素）；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "bubble_height": _bounded_int("PET_OPENING_BUBBLE_HEIGHT", 240, 90, 500),  # 开场白卡片高度（像素）；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "font_family": _env_text("PET_OPENING_FONT_FAMILY", bubble["font_family"]),  # 字体名称；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "font_size": _bounded_int("PET_OPENING_FONT_SIZE", bubble["font_size"], 9, 30),  # 字号；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "text_color": _env_text("PET_OPENING_TEXT_COLOR", bubble["text_color"]),  # 文字颜色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "background_color": _env_text("PET_OPENING_BG_COLOR", bubble["background_color"]),  # 背景颜色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "border_color": _env_text("PET_OPENING_BORDER_COLOR", bubble["border_color"]),  # 边框颜色；_env_text 返回去空白的配置文字，缺失时用第二参数，省略第二参数则默认为空串。
        "border_radius": _bounded_int("PET_OPENING_BORDER_RADIUS", 26, 0, 40),  # 圆角大小；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
        "padding": _bounded_int("PET_OPENING_PADDING", 22, 4, 40),  # 卡片内部留白大小；参数依次为环境变量名、默认值、最小值、最大值，越界数字会被夹到范围内。
    }  # 结束上面跨行构造的列表/字典或函数调用，不是额外执行步骤。


def get_learning_settings() -> tuple[Path, str]:  # 定义函数；参数与返回值说明见函数体开头，定义本身不会立即执行函数体。
    # 传入：无。
    # 返回：(数据库绝对路径 Path, 用户 ID 字符串)。
    # 作用：确定学习记录存储位置和身份，不在此读写数据库。
    _load_env()  # 先尝试加载 .env；已有环境变量优先，不强制覆盖。
    configured = os.getenv("PET_LEARNING_DB", "").strip()  # 读取学习记录数据库路径配置，与 Markdown 笔记目录分开管理。
    path = Path(configured).expanduser() if configured else PROJECT_DIR / "data" / "learning.sqlite"  # 有配置用其路径，未配置则使用项目 data/learning.sqlite 数据库文件。
    if not path.is_absolute():  # 判断是否为相对路径；相对配置统一从项目目录出发。
        path = PROJECT_DIR / path  # 给相对路径补上项目根目录，不依赖终端当前工作目录。
    user_id = os.getenv("PET_USER_ID", "local-user").strip() or "local-user"  # 取用户标识；缺失、空串或纯空白都回退到 local-user。
    return path.resolve(), user_id  # 返回二元组：绝对数据库路径和用户 ID；此处不连接数据库。
