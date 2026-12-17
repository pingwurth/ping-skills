"""pojo.config 唯一解析器与 POJO 文件判定。"""

from __future__ import annotations

from pathlib import Path

POJO_CONFIG_FILE = Path(__file__).resolve().parent.parent / "rules" / "pojo.config"

DEFAULT_DIRS = frozenset({
    "config", "pojo", "po", "do", "dto",
    "bo", "vo", "entity", "model", "reqvo", "respvo", "dataobject",
})
DEFAULT_SUFFIXES = (
    "config.java", "po.java", "do.java",
    "dto.java", "bo.java", "vo.java", "entity.java",
    "model.java", "properties.java", "message.java",
    "notification.java", "event.java", "request.java",
    "response.java", "param.java", "params.java",
)

# 位于 model/config 等业务包下的 Spring Bean / 工具 / 服务类不是 POJO
NON_POJO_SUFFIXES = (
    "controller.java", "service.java", "serviceimpl.java",
    "mapper.java", "dao.java", "repository.java",
    "configuration.java", "autoconfiguration.java",
    "filter.java", "aspect.java", "interceptor.java",
    "handler.java", "typehandler.java", "listener.java",
    "consumer.java", "producer.java", "subscriber.java",
    "factory.java", "factoryimpl.java", "manager.java",
    "util.java", "utils.java", "helper.java",
    "convert.java", "converter.java", "adapter.java",
    "advisor.java", "provider.java", "job.java",
    "task.java", "runner.java", "decorator.java",
    "client.java", "clientimpl.java", "validator.java",
    "test.java", "tests.java", "integrationtest.java",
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


def is_test_java_file(rel: str) -> bool:
    norm = rel.replace("\\", "/").lower()
    return norm.startswith("src/test/") or "/src/test/" in norm


def is_pojo_file(
    rel_or_abs: Path,
    repo: Path,
    directories: frozenset[str],
    suffixes: tuple[str, ...],
) -> bool:
    # 不解析符号链接：是不是 POJO 按给出的路径算（diff 列出的路径换了链接，检查跟着这个路径走），内容照常读链接指向的文件。
    # 以前按解析后的路径算：POJO 目录下的文件换成指向别的目录的链接，整个文件就静默失去了 POJO 检查
    try:
        parts = rel_or_abs.relative_to(repo).parts
    except ValueError:                           # 相对路径（不经仓库根拼出来），或者不在仓库里
        parts = rel_or_abs.parts
    java_idx = _src_main_java_index(parts)
    if java_idx is None:
        return False
    fname_lower = rel_or_abs.name.lower()
    if fname_lower.endswith(NON_POJO_SUFFIXES):
        return False
    source_parts = parts[java_idx + 1:-1]
    return any(p.lower() in directories for p in source_parts) or fname_lower.endswith(suffixes)
