"""pojo.config 唯一解析器与 POJO 文件判定。"""

from __future__ import annotations

from pathlib import Path

POJO_CONFIG_FILE = Path(__file__).resolve().parent.parent / "rules" / "pojo.config"

DEFAULT_DIRS = frozenset({
    "config", "configuration", "pojo", "po", "do", "dto",
    "bo", "vo", "entity", "model", "reqvo", "respvo",
})
DEFAULT_SUFFIXES = (
    "config.java", "configuration.java", "po.java", "do.java",
    "dto.java", "bo.java", "vo.java", "entity.java",
    "model.java", "properties.java",
)


def load_pojo_config(config_path: Path = POJO_CONFIG_FILE) -> tuple[frozenset[str], tuple[str, ...]]:
    directories: set[str] = set()
    suffixes: list[str] = []
    if config_path.is_file():
        current: str | None = None
        for raw in config_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = line[1:-1].lower()
                continue
            if current == "pojo-dir":
                directories.add(line.lower())
            elif current == "pojo-file":
                suffixes.append(line.lower())
    if not directories:
        directories = set(DEFAULT_DIRS)
    if not suffixes:
        suffixes = list(DEFAULT_SUFFIXES)
    return frozenset(directories), tuple(dict.fromkeys(suffixes))


def _src_main_java_index(parts: tuple[str, ...]) -> int | None:
    for i in range(len(parts) - 2):
        if tuple(p.lower() for p in parts[i:i + 3]) == ("src", "main", "java"):
            return i + 2
    return None


def is_pojo_file(
    rel_or_abs: Path,
    repo: Path,
    directories: frozenset[str],
    suffixes: tuple[str, ...],
) -> bool:
    try:
        parts = rel_or_abs.resolve().relative_to(repo.resolve()).parts
    except ValueError:
        parts = rel_or_abs.parts
    java_idx = _src_main_java_index(parts)
    if java_idx is None:
        return False
    source_parts = parts[java_idx + 1:-1]
    return any(p.lower() in directories for p in source_parts) or rel_or_abs.name.lower().endswith(suffixes)
