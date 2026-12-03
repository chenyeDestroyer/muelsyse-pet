"""历史入口兼容转发，实际实现为learning_eval.retrieval。"""
from importlib import import_module as _import_module
import sys as _sys
_target = _import_module('learning_eval.retrieval')
if __name__ == '__main__' and hasattr(_target, 'main'):
    raise SystemExit(_target.main())
_sys.modules[__name__] = _target
