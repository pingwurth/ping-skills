"""dd —— design-doc-writer 的确定性引擎。入口是同目录的 dd.py，模块清单见它的 docstring。

这里只做再导出：测试与外部脚本按 `dd.<name>` 取用台账层与门禁的公开面。
"""
from .gates import PLACEHOLDERS, _content_fingerprint  # noqa: F401
from .ledger import (  # noqa: F401
    DDError, DIMENSIONS, LEDGER_VERSION, MANIFEST_DEFAULTS, PHASES, SHAPE_PRESETS,
    artifact_dir, compute_frontier, default_log_path, ledger_path, load_ledger, question_stats,
    resolve_output_dir, save_ledger, validate_ledger,
)
from .lifecycle import detect_context_docs, detect_standards_docs  # noqa: F401
from .questions import _assert_acyclic  # noqa: F401
