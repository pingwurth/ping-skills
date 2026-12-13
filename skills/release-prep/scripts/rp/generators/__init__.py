"""生成器按需安全加载器（仅由 generate 子命令触发，绝不在 scan 阶段加载项目代码）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Callable

from ..common import PROJECT_GENERATORS_REL, RpError, safe_path_under
from ..rules import MaterialRule
from ..templates import GeneratorHint, TemplateMatch, probe_generator_file
from .base import BaseGenerator, GenerateContext, GenerateResult
from .generic_office import OFFICE_GENERATORS
from .generic_text import GenericTextGenerator


class _FunctionPairGenerator(BaseGenerator):
    """适配仅定义 extract(ctx) + render(ctx, data) 两个函数的轻量插件模块。"""

    def __init__(
        self,
        mat_id: str,
        extract_fn: Callable[[GenerateContext], dict[str, Any]],
        render_fn: Callable[[GenerateContext, dict[str, Any]], GenerateResult],
    ) -> None:
        self.material_id = mat_id
        self._extract_fn = extract_fn
        self._render_fn = render_fn

    def extract(self, ctx: GenerateContext) -> dict[str, Any]:
        return self._extract_fn(ctx)

    def render(self, ctx: GenerateContext, data: dict[str, Any]) -> GenerateResult:
        return self._render_fn(ctx, data)


class _SingleFunctionGenerator(BaseGenerator):
    """适配仅定义 generate(ctx) 单函数的插件模块；严格遵守 dry_run 绝不落盘契约。"""

    def __init__(self, mat_id: str, gen_fn: Callable[[GenerateContext], GenerateResult]) -> None:
        self.material_id = mat_id
        self._gen_fn = gen_fn

    def run(self, ctx: GenerateContext) -> GenerateResult:
        if ctx.dry_run:
            return GenerateResult(
                output_files=[],
                summary="dry-run 模式：单函数 generate(ctx) 插件不支持分段预览，已跳过执行且未写入文件",
                extracted_data={},
                auto_complete=False,
            )
        return self._gen_fn(ctx)


def _load_module_from_hint(repo: Path, hint: GeneratorHint) -> Any:
    allowed_base = (
        (repo / PROJECT_GENERATORS_REL).resolve()
        if hint.source == "project"
        else Path(__file__).resolve().parent
    )
    rel_name = hint.path.name
    checked_path = safe_path_under(allowed_base, rel_name, "生成器脚本路径", forbid_root=True)

    mod_name = f"rp_ext_gen_{hint.source}_{hint.name}"
    spec = importlib.util.spec_from_file_location(mod_name, checked_path)
    if spec is None or spec.loader is None:
        raise RpError(f"无法加载生成器脚本: {checked_path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        raise RpError(
            f"生成器 '{hint.name}' 缺少可选依赖模块 '{exc.name}' ({checked_path})",
            f"请安装所需依赖（例如 pip install {exc.name}）后重试",
        ) from exc
    except Exception as exc:
        raise RpError(f"加载生成器脚本 '{checked_path}' 失败: {exc}") from exc
    return module


def _instantiate_from_module(module: Any, mat_id: str, path: Path) -> BaseGenerator:
    # 1) 模块显式导出 GENERATOR 实例
    inst = getattr(module, "GENERATOR", None)
    if isinstance(inst, BaseGenerator):
        return inst

    # 2) 模块显式导出名为 Generator 的 BaseGenerator 子类
    gen_cls = getattr(module, "Generator", None)
    if isinstance(gen_cls, type) and issubclass(gen_cls, BaseGenerator) and gen_cls is not BaseGenerator:
        try:
            return gen_cls()
        except Exception as exc:
            raise RpError(f"初始化生成器 '{path}' 的 Generator 类失败: {exc}") from exc

    # 3) 仅扫描本模块内定义的 BaseGenerator 子类（排除从外部 import 进来的辅助类如 GenericTextGenerator）
    mod_name = getattr(module, "__name__", "")
    for attr in vars(module).values():
        if (
            isinstance(attr, type)
            and issubclass(attr, BaseGenerator)
            and attr is not BaseGenerator
            and getattr(attr, "__module__", "") == mod_name
        ):
            try:
                return attr()
            except Exception as exc:
                raise RpError(f"初始化生成器 '{path}' 的 {attr.__name__} 失败: {exc}") from exc

    # 4) 模块导出 extract + render 函数对
    extract_fn = getattr(module, "extract", None)
    render_fn = getattr(module, "render", None)
    if callable(extract_fn) and callable(render_fn):
        return _FunctionPairGenerator(mat_id, extract_fn, render_fn)

    # 5) 模块导出单入口 generate(ctx) 函数
    gen_fn = getattr(module, "generate", None)
    if callable(gen_fn):
        return _SingleFunctionGenerator(mat_id, gen_fn)

    raise RpError(
        f"生成器脚本 '{path}' 未按契约导出 Generator 子类、extract/render 或 generate 函数",
        "请参考 references/extending.md 检查生成器插件接口",
    )


def resolve_generator(
    repo: Path,
    material: MaterialRule,
    template: TemplateMatch,
) -> tuple[BaseGenerator | None, str]:
    """
    为指定物料解析生成器实例，返回 (generator_or_none, source_label)。
    仅应在用户明确触发 generate 时调用。
    """
    hint = probe_generator_file(repo, material)
    if hint is not None:
        module = _load_module_from_hint(repo, hint)
        gen = _instantiate_from_module(module, material.id, hint.path)
        return gen, f"{hint.source}:{hint.name}"

    office_gen = OFFICE_GENERATORS.get(template.path.suffix.lower())
    if office_gen is not None:
        return office_gen(), "builtin:generic_office"

    if template.is_text:
        return GenericTextGenerator(), "builtin:generic_text"

    return None, ""
