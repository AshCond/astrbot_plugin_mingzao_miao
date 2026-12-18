"""astrbot_plugin_mingzao_miao —— 早晚安~ 生活记录插件。"""

# 必须先定义版本，再导入 main；main.py 会 `from . import __version__`。
# 顺序颠倒会造成循环导入（__init__ 尚未定义该名字，main 就去找它）。
__version__ = "0.3.0"

from .main import MingzaoMiaoPlugin

__all__ = ["MingzaoMiaoPlugin", "__version__"]
