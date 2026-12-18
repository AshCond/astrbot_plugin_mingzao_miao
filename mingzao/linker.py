"""只读联想探测。

红线（用户硬要求）：
1. 不 import 任何记忆插件模块；
2. 不读取、不打开 memory_companion / livingmemory 的数据库文件；
3. 绝不调用任何外部记忆写入桥接或"记住"接口；
4. 只做「模块是否存在 + 数据目录是否存在」的存在性探测；
5. 默认关闭，且结果只用于面板展示，绝不进入 LLM 提示词、绝不写回任何库。

没有记忆插件时，本模块返回全部 not_installed，本插件照常运行。
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any, Dict, List


def _astrbot_data_dir() -> Path:
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
        return Path(get_astrbot_data_path())
    except Exception:
        return Path("data")


def _module_exists(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:
        return False


class Linker:
    """不对记忆做任何写操作的存在性探测器。"""

    PROBES = {
        "memory_companion": {
            "module": "astrbot_plugin_memory_companion",
            "dir": "astrbot_plugin_memory_companion",
            "data": "astrbot_plugin_memory_companion",
            "label": "我会牢牢记住你",
        },
        "livingmemory": {
            "module": "astrbot_plugin_livingmemory",
            "dir": "astrbot_plugin_livingmemory",
            "data": "astrbot_plugin_livingmemory",
            "label": "LivingMemory",
        },
    }

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = bool(enabled)

    def probe(self) -> Dict[str, Any]:
        """只返回存在性，不含任何记忆内容或路径细节。"""
        base = _astrbot_data_dir()
        plugins_dir = base / "plugins"
        data_dir = base / "plugin_data"
        items: List[Dict[str, Any]] = []
        for key, meta in self.PROBES.items():
            module_ok = _module_exists(meta["module"])
            dir_ok = (plugins_dir / meta["dir"]).exists()
            data_ok = (data_dir / meta["data"]).exists()
            installed = module_ok or dir_ok
            items.append({
                "key": key,
                "label": meta["label"],
                "installed": installed,
                "state": "installed" if installed else "not_installed",
                "has_data": bool(data_ok),  # 只说有没有数据目录，绝读内容
            })
        return {
            "enabled": self.enabled,
            "readonly": True,
            "writes_to_memory": False,
            "items": items,
            "note": "只读存在性探测，不导入记忆插件、不读写其数据库、不污染记忆。",
        }
