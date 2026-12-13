"""通用安全专项扫描器（SQL 拼接、多语言硬编码密钥、危险反序列化、命令注入、Controller 缺鉴权）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from psr.config import ReviewConfig
from psr.models import Finding, extract_snippet, make_finding_id
from psr.parser import (
    JavaTypeInfo,
    annotation_simple_name,
    build_line_starts,
    extract_annotation_paths,
    find_matching_delim,
    mask_c_like,
    mask_python,
    mask_xml_comments,
    offset_to_line,
    split_ident_tokens,
    split_lines_lf,
    split_top_level,
)

# ── SQL 拼接 ──
_MYBATIS_DOLLAR_RE = re.compile(r"\$\{\s*([^}\r\n]+?)\s*\}")
_MYBATIS_SAFE_OGNL_LITERAL_RE = re.compile(
    r"""^@[A-Za-z0-9_.$]+@[A-Za-z0-9_$]+\s*\(\s*(?:(?:'[^']*'|"[^"]*"|-?\d+(?:\.\d+)?|true|false)\s*(?:,\s*)?)*\)$"""
)
_ORDER_GROUP_BEFORE_RE = re.compile(r"\b(?:ORDER|GROUP)\s+BY\b[^;]{0,80}$", re.IGNORECASE | re.DOTALL)
_XML_TAG_RE = re.compile(r"<[^>]+>")
_SQL_CLAUSE_RE = re.compile(
    r"\b(?:SELECT\b.{0,120}\bFROM\b|DELETE\s+FROM\b|UPDATE\s+[\w`\.\"]+\s+SET\b|INSERT\s+INTO\b)",
    re.IGNORECASE,
)
_JAVA_LOG_LINE_RE = re.compile(r"^\s*(?:log|logger|LOG|LOGGER|System\.out|System\.err)\s*\.")
_JAVA_SQL_CONCAT_RE = re.compile(
    r'(?:"[^"]*\b(?:SELECT\b[^"]*\bFROM\b|DELETE\s+FROM\b|UPDATE\s+[\w`]+\s+SET\b|INSERT\s+INTO\b|WHERE\s+[\w`.]+\s*(?:=|LIKE|IN)\s*)[^"]*"\s*\+\s*[A-Za-z_$][\w$.()]*)',
    re.IGNORECASE,
)
_JAVA_SQL_FORMAT_RE = re.compile(
    r'String\s*\.\s*format\s*\(\s*"[^"]*\b(?:SELECT\b[^"]*\bFROM\b|DELETE\s+FROM\b|UPDATE\s+[\w`]+\s+SET\b|INSERT\s+INTO\b)[^"]*%s',
    re.IGNORECASE,
)
_PY_SQL_INJECT_RE = re.compile(
    r"""(?:\.\s*(?:execute|executemany|raw)\s*\(|\btext\s*\()\s*(?:f["'][^"']*(?:SELECT\b|DELETE\s+FROM\b|UPDATE\b|INSERT\s+INTO\b)[^"']*\{[^}]+\}|["'][^"']*(?:SELECT\b|DELETE\s+FROM\b|UPDATE\b|INSERT\s+INTO\b)[^"']*["']\s*(?:\+|\.format\s*\(|%))""",
    re.IGNORECASE,
)
_JS_SQL_INJECT_RE = re.compile(
    r"""(?:`[^`]*\b(?:SELECT\b[^`]*\bFROM\b|DELETE\s+FROM\b|UPDATE\s+[\w`]+\s+SET\b|INSERT\s+INTO\b)[^`]*\$\{[^}]+\}|(?:\.(?:query|execute|raw)\s*\(\s*["'][^"']*\b(?:SELECT\b|DELETE\s+FROM\b|UPDATE\b|INSERT\s+INTO\b)[^"']*["']\s*\+\s*[A-Za-z_$]))""",
    re.IGNORECASE,
)

# ── 硬编码密钥 ──
_HIGH_CONF_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PRIVATE_KEY_HEADER", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("ALIYUN_ACCESS_KEY", re.compile(r"\bLTAI[A-Za-z0-9]{16,24}\b")),
    ("GITHUB_TOKEN", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("API_SK_TOKEN", re.compile(r"\bsk-(?:live-|proj-|ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b")),
    ("JDBC_PASSWORD", re.compile(r"jdbc:[a-z0-9:]+://[^\s\"']*[?&;]password=([^&\s\"'$#{]+)", re.IGNORECASE)),
)
_STRONG_SECRET_KEY_RE = re.compile(
    r"^(?:[\w.-]*?(?:password|passwd|app[_-]?secret|access[_-]?key[_-]?secret|secret[_-]?access[_-]?key|private[_-]?key|client[_-]?secret|jwt[_-]?secret|sign[_-]?secret|api[_-]?secret|db[_-]?pass|redis[_-]?password|encrypt[_-]?key))$",
    re.IGNORECASE,
)
_WEAK_SECRET_KEY_RE = re.compile(
    r"^(?:[\w.-]*?(?:api[_-]?key|secret[_-]?key|auth[_-]?token|access[_-]?token|bearer[_-]?token|webhook[_-]?secret))$",
    re.IGNORECASE,
)
_SECRET_META_SUFFIX_RE = re.compile(
    r"(?:type|mode|header|name|field|param|pattern|regex|length|len|expire|timeout|seconds|millis|days|prefix|suffix|enabled|enable|flag|count|max|min|path|file|url|uri|msg|message|tip|hint|desc|label|title|format|algo|algorithm|encoder|class|bean|provider|strategy|policy|rule|level|key_id|keyid|id|index|column|prop|property)$",
    re.IGNORECASE,
)
_SECRET_META_PREFIX_RE = re.compile(
    r"^(?:header|http_header|param|field|prop|property|config_key|label|msg|tip|title|placeholder|i18n)[_-]",
    re.IGNORECASE,
)
_LOCALE_PATH_RE = re.compile(r"/(?:locales?|i18n|lang|langs)/", re.IGNORECASE)
_HTTP_HEADER_VAL_RE = re.compile(r"^X-[A-Za-z0-9-]+$")
_UI_LABEL_SECRET_RE = re.compile(r"\s.*\b(?:password|passwd|secret|token|key)\b|\b(?:password|passwd|secret|token|key)\b.*\s", re.IGNORECASE)
_CODE_ASSIGN_SECRET_RE = re.compile(
    r"""(?:\b([A-Za-z_][\w]*)\s*[:=]\s*["']([^"'\r\n]{6,160})["']|["']([A-Za-z_][\w.-]*)["']\s*:\s*["']([^"'\r\n]{6,160})["'])"""
)
_CFG_ASSIGN_SECRET_RE = re.compile(
    r"""^\s*(?:export\s+)?([A-Za-z0-9_.-]+)\s*[:=]\s*["']?([^"'\r\n#]{6,160})["']?\s*(?:#.*)?$"""
)
_XML_PROP_ATTR_RE = re.compile(
    r"""\b(?:name|key)\s*=\s*["']([^"'\r\n]+)["'][^>]*?\bvalue\s*=\s*["']([^"'\r\n]{6,160})["']|\bvalue\s*=\s*["']([^"'\r\n]{6,160})["'][^>]*?\b(?:name|key)\s*=\s*["']([^"'\r\n]+)["']""",
    re.IGNORECASE,
)
_XML_ELEM_TEXT_RE = re.compile(r"<([A-Za-z_][\w.-]*)\b[^>]*>([^<\r\n]{6,160})</\1\s*>")

# ── 危险反序列化与命令执行 ──
_JAVA_DESER_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("ObjectInputStream", re.compile(r"\bnew\s+ObjectInputStream\s*\("), "使用 Java 原生 ObjectInputStream 反序列化不可信数据可导致远程代码执行（RCE）"),
    ("XMLDecoder", re.compile(r"\bnew\s+XMLDecoder\s*\("), "使用 XMLDecoder 解析外部 XML 可触发任意类实例化与命令执行"),
    ("Fastjson.AutoType", re.compile(r"\bsetAutoTypeSupport\s*\(\s*true\s*\)|Feature\s*\.\s*SupportAutoType\b"), "开启 Fastjson AutoType 极易触发历史反序列化 RCE 漏洞"),
    ("Fastjson.ObjectClass", re.compile(r"\bJSON\s*\.\s*parseObject\s*\([^;]*,\s*Object\s*\.\s*class\s*\)"), "Fastjson 将输入反序列化为 Object.class 存在多态反序列化风险"),
    ("SnakeYAML.Unsafe", re.compile(r"\bnew\s+Yaml\s*\(\s*\)"), "无参 new Yaml() 默认允许反序列化任意 Java 类型，应显式传入 SafeConstructor"),
)
_JAVA_XSTREAM_RE = re.compile(r"\bnew\s+XStream\s*\(")
_JAVA_XSTREAM_SAFE_RE = re.compile(r"\b(?:allowTypes|addPermission|setupDefaultSecurity|allowTypeHierarchy)\b")
_JAVA_CMD_EXEC_HEAD_RE = re.compile(r"\b(?:Runtime\s*\.\s*getRuntime\s*\(\s*\)\s*\.\s*exec|new\s+ProcessBuilder)\s*\(")

_PY_DESER_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("pickle.load", re.compile(r"\b(?:pickle|cPickle|dill|shelve)\s*\.\s*(?:loads|load)\s*\("), "Python pickle/dill 反序列化不可信数据可直接执行任意代码"),
    ("marshal.loads", re.compile(r"\bmarshal\s*\.\s*loads\s*\("), "marshal.loads 不适用于不可信输入，存在崩溃与代码执行风险"),
)
_PY_YAML_LOAD_HEAD_RE = re.compile(r"\byaml\s*\.\s*load\s*\(")
_PY_CMD_OS_HEAD_RE = re.compile(r"\bos\s*\.\s*(?:system|popen)\s*\(")
_PY_CMD_SUBPROC_HEAD_RE = re.compile(r"\bsubprocess\s*\.\s*(?:run|Popen|call|check_call|check_output)\s*\(")

_JS_EVAL_HEAD_RE = re.compile(r"(?<![.\w$])\b(?:eval|new\s+Function)\s*\(")
_JS_EXEC_BARE_HEAD_RE = re.compile(r"(?<![.\w$])\b(exec|execSync)\s*\(")
_JS_EXEC_QUAL_HEAD_RE = re.compile(r"(?<![.\w$])\b([A-Za-z_$][\w$]*)\s*\.\s*(exec|execSync)\s*\(")
_JS_CP_IMPORT_NAMED_RE = re.compile(
    r"""import\s*\{([^}]+)\}\s*from\s*['"](?:node:)?child_process['"]"""
)
_JS_CP_REQUIRE_DESTRUCT_RE = re.compile(
    r"""(?:const|let|var)\s*\{([^}]+)\}\s*=\s*require\s*\(\s*['"](?:node:)?child_process['"]\s*\)"""
)
_JS_CP_NS_RE = re.compile(
    r"""(?:import\s+(?:\*\s+as\s+)?([A-Za-z_$][\w$]*)\s+from\s*['"](?:node:)?child_process['"]|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*require\s*\(\s*['"](?:node:)?child_process['"]\s*\))"""
)

# ── Spring Controller 鉴权 ──
_CONTROLLER_ANNOTS = frozenset({"RestController", "Controller"})
_MAPPING_ANNOTS = frozenset({"RequestMapping", "GetMapping", "PostMapping", "PutMapping", "DeleteMapping", "PatchMapping"})
_WRITE_MAPPING_ANNOTS = frozenset({"PostMapping", "PutMapping", "DeleteMapping", "PatchMapping"})


def _line_hit(line: int, added_lines: set[int] | None) -> bool:
    return added_lines is None or line in added_lines


def _span_hit(start_line: int, end_line: int, added_lines: set[int] | None) -> bool:
    if added_lines is None:
        return True
    return any(ln in added_lines for ln in range(start_line, end_line + 1))


def _make_finding(
    cfg: ReviewConfig,
    rule_id: str,
    rel_file: str,
    lines: list[str],
    line: int,
    symbol: str,
    reason: str,
    evidence: str = "",
    *,
    severity_override: str | None = None,
    confidence_override: str | None = None,
) -> Finding:
    spec = cfg.rule(rule_id)
    return Finding(
        id=make_finding_id(rule_id, rel_file, line, symbol),
        rule_id=rule_id,
        category=spec.category,
        severity=severity_override or spec.severity,
        confidence=confidence_override or spec.confidence,
        file=rel_file,
        line=line,
        end_line=line,
        symbol=symbol,
        reason=reason,
        fix_suggestion=spec.fix_hint,
        snippet=extract_snippet(lines, line, line),
        evidence=evidence,
    )


def _is_placeholder_secret(val: str, cfg: ReviewConfig) -> bool:
    s = val.strip()
    if len(s) < 6:
        return True
    low = s.lower()
    if low in ("true", "false", "null", "none", "undefined", "localhost", "127.0.0.1"):
        return True
    if re.fullmatch(r"[\d._-]+", s):
        return True
    if any(mk in low for mk in cfg.secret_placeholder_markers):
        return True
    if s.startswith(("/", "./", "../", "classpath:", "file:", "http://", "https://")) and "@" not in s:
        return True
    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", s):
        # 典型常量/环境变量名引用而非密钥字面量
        return True
    if re.fullmatch(r"(?:[a-z]+\.){2,}[A-Za-z0-9_]+", s):
        # 包名/配置键路径，如 com.example.auth.secret
        return True
    return False


def _is_pure_literal_arg(arg_text: str) -> bool:
    """判断单个调用参数是否为纯字符串/字面量列表（无变量或拼接；允许单引号内含双引号或反之）。"""
    s = arg_text.strip()
    if not s:
        return True
    lit = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
    if re.fullmatch(lit, s):
        return True
    if re.fullmatch(rf"(?:\[|new\s+String\s*\[\s*\]\s*\{{)\s*(?:{lit}\s*,?\s*)+\s*(?:\]|\}})", s):
        return True
    return False


def _iter_balanced_calls(no_comments: str, masked: str, head_re: re.Pattern[str]):
    """在已遮罩字符串/注释的文本中匹配调用头，用括号配对提取完整多行/嵌套参数（从 no_comments 切片保留字面量）。"""
    for m in head_re.finditer(masked):
        lp = m.end() - 1
        rp = find_matching_delim(masked, lp, "(", ")")
        if rp == -1:
            continue
        yield m, no_comments[lp + 1:rp]


def _is_public_path(full_path: str, patterns: tuple[str, ...]) -> bool:
    """按 URL 路径段边界匹配公开路径，避免 '/login' 误豁免 '/admin/loginLog/clear'。"""
    path_segs = [seg.lower() for seg in full_path.strip("/").split("/") if seg]
    for pat in patterns:
        pat_segs = [seg.lower() for seg in pat.strip("/").split("/") if seg]
        if not pat_segs:
            continue
        plen = len(pat_segs)
        for i in range(len(path_segs) - plen + 1):
            if path_segs[i:i + plen] == pat_segs:
                return True
    return False


def _has_id_param_name(name: str) -> bool:
    """按驼峰/下划线词边界判断参数名是否表示对象 ID（排除 valid/paid/rapid 等子串误命中）。"""
    toks = split_ident_tokens(name)
    return bool(toks) and toks[-1] in ("id", "ids")


def scan_secrets(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """跨语言硬编码密钥与凭据扫描（支持代码文件与 YAML/Properties/Env/XML 配置）。"""
    if not cfg.is_enabled("SEC_HARDCODED_SECRET"):
        return []

    suffix = Path(rel_file).suffix.lower()
    fname = Path(rel_file).name.lower()
    lines = split_lines_lf(source)
    if suffix in (".java", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        clean = mask_c_like(source, mask_strings=False, allow_backtick=(suffix != ".java"))
    elif suffix == ".py":
        clean = mask_python(source, mask_strings=False)
    elif suffix == ".xml":
        clean = mask_xml_comments(source)
    else:
        clean = source

    clean_lines = split_lines_lf(clean)
    findings: list[Finding] = []
    hit_lines: set[int] = set()
    is_config_file = suffix in (".yml", ".yaml", ".properties", ".env", ".conf", ".ini", ".sh") or fname.startswith(".env")

    for idx, line_text in enumerate(clean_lines, 1):
        if not _line_hit(idx, added_lines):
            continue
        stripped = line_text.strip()
        if not stripped:
            continue
        if is_config_file and (stripped.startswith("#") or stripped.startswith("!")):
            continue

        # 1. 高置信密钥签名
        matched_sig = False
        for sig_name, pat in _HIGH_CONF_SECRET_PATTERNS:
            m = pat.search(line_text)
            if not m:
                continue
            if sig_name == "JDBC_PASSWORD":
                pw_val = m.group(1)
                if _is_placeholder_secret(pw_val, cfg):
                    continue
            hit_lines.add(idx)
            matched_sig = True
            findings.append(
                _make_finding(
                    cfg,
                    "SEC_HARDCODED_SECRET",
                    rel_file,
                    lines,
                    idx,
                    sig_name,
                    f"检测到高置信硬编码密钥特征（{sig_name}），存在凭据泄露风险",
                    evidence=f"pattern={sig_name}",
                )
            )
            break
        if matched_sig:
            continue

        # 2. 按键名赋值检测（跳过 i18n/locale 文案表文件，高置信私钥/AK 签名仍由步骤 1 覆盖）
        if _LOCALE_PATH_RE.search("/" + rel_file.replace("\\", "/")):
            continue
        pairs: list[tuple[str, str]] = []
        if is_config_file:
            m_cfg = _CFG_ASSIGN_SECRET_RE.match(line_text)
            if m_cfg:
                pairs.append((m_cfg.group(1), m_cfg.group(2).strip()))
        elif suffix == ".xml":
            for m_xp in _XML_PROP_ATTR_RE.finditer(line_text):
                k = m_xp.group(1) or m_xp.group(4) or ""
                v = m_xp.group(2) or m_xp.group(3) or ""
                if k and v:
                    pairs.append((k.strip(), v.strip()))
            for m_xe in _XML_ELEM_TEXT_RE.finditer(line_text):
                pairs.append((m_xe.group(1).strip(), m_xe.group(2).strip()))
            for m_ca in _CODE_ASSIGN_SECRET_RE.finditer(line_text):
                k = m_ca.group(1) or m_ca.group(3) or ""
                v = m_ca.group(2) or m_ca.group(4) or ""
                if k and v:
                    pairs.append((k, v))
        else:
            for m_ca in _CODE_ASSIGN_SECRET_RE.finditer(line_text):
                k = m_ca.group(1) or m_ca.group(3) or ""
                v = m_ca.group(2) or m_ca.group(4) or ""
                if k and v:
                    pairs.append((k, v))

        for key_name, val in pairs:
            if idx in hit_lines:
                break
            leaf_key = key_name.rsplit(".", 1)[-1]
            if leaf_key.lower() in cfg.secret_whitelist or key_name.lower() in cfg.secret_whitelist:
                continue
            if _SECRET_META_SUFFIX_RE.search(leaf_key) or _SECRET_META_PREFIX_RE.search(leaf_key):
                continue
            if val.strip().lower() == leaf_key.lower() or _HTTP_HEADER_VAL_RE.match(val.strip()) or _UI_LABEL_SECRET_RE.search(val):
                continue
            if _is_placeholder_secret(val, cfg):
                continue

            if _STRONG_SECRET_KEY_RE.match(leaf_key):
                hit_lines.add(idx)
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_HARDCODED_SECRET",
                        rel_file,
                        lines,
                        idx,
                        key_name,
                        f"字段/配置项 {key_name} 疑似硬编码敏感凭据字面量，禁止明文入库",
                        evidence=f"key={key_name}",
                    )
                )
            elif _WEAK_SECRET_KEY_RE.match(leaf_key):
                # 弱命名键默认定 P2/low 交由 AI 复核（避免把普通业务 token/keyName 误杀阻断 CI）
                spec = cfg.rule("SEC_HARDCODED_SECRET")
                sev = "P2" if spec.severity == "P0" else spec.severity
                hit_lines.add(idx)
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_HARDCODED_SECRET",
                        rel_file,
                        lines,
                        idx,
                        key_name,
                        f"字段/配置项 {key_name} 赋予了疑似凭据字面量，请确认是否为真实密钥",
                        evidence=f"key={key_name}, tier=weak",
                        severity_override=sev,
                        confidence_override="low",
                    )
                )

    return findings


def scan_mybatis_xml_security(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
    *,
    has_sev_override: bool = False,
) -> list[Finding]:
    """扫描 MyBatis Mapper XML 中的 ${...} SQL 注入风险。"""
    if not cfg.is_enabled("SEC_SQL_INJECTION"):
        return []
    lines = split_lines_lf(source)
    clean = mask_xml_comments(source)
    line_starts = build_line_starts(source)
    findings: list[Finding] = []

    for m in _MYBATIS_DOLLAR_RE.finditer(clean):
        ln = offset_to_line(line_starts, m.start())
        if not _line_hit(ln, added_lines):
            continue
        expr = m.group(1).strip()
        # 豁免仅带纯字面量参数的 OGNL 静态工具方法，如 ${@pkg.SqlDialectUtils@formatDate('create_time')}
        if _MYBATIS_SAFE_OGNL_LITERAL_RE.match(expr):
            continue
        before_raw = clean[max(0, m.start() - 120):m.start()]
        before_plain = _XML_TAG_RE.sub(" ", before_raw)
        is_order_by = bool(_ORDER_GROUP_BEFORE_RE.search(before_plain))
        if is_order_by and cfg.allow_order_by_dollar:
            continue

        if is_order_by:
            sev = None if has_sev_override else "P1"
            findings.append(
                _make_finding(
                    cfg,
                    "SEC_SQL_INJECTION",
                    rel_file,
                    lines,
                    ln,
                    f"${{{expr}}}",
                    f"MyBatis XML 在 ORDER BY/GROUP BY 子句中使用非预编译拼接 ${{{expr}}}，若未在 Java 层做白名单映射则存在 SQL 注入风险",
                    evidence="context=ORDER_BY_DOLLAR",
                    severity_override=sev,
                    confidence_override="medium",
                )
            )
        else:
            findings.append(
                _make_finding(
                    cfg,
                    "SEC_SQL_INJECTION",
                    rel_file,
                    lines,
                    ln,
                    f"${{{expr}}}",
                    f"MyBatis XML 使用非预编译字符串拼接 ${{{expr}}}，直接存在 SQL 注入风险",
                    evidence="context=MYBATIS_DOLLAR",
                )
            )

    return findings


def scan_java_security(
    rel_file: str,
    source: str,
    masked: str,
    line_starts: list[int],
    types: list[JavaTypeInfo],
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> tuple[list[Finding], list[dict[str, Any]]]:
    """扫描 Java 文件的 SQL 拼接、反序列化、命令注入与 Controller 缺鉴权。"""
    lines = split_lines_lf(source)
    no_comments = mask_c_like(source, mask_strings=False)
    no_comment_lines = split_lines_lf(no_comments)
    findings: list[Finding] = []
    hotspots: list[dict[str, Any]] = []

    # 1. SQL 拼接
    if cfg.is_enabled("SEC_SQL_INJECTION"):
        for idx, ltxt in enumerate(no_comment_lines, 1):
            if not _line_hit(idx, added_lines) or _JAVA_LOG_LINE_RE.match(ltxt):
                continue
            if _JAVA_SQL_CONCAT_RE.search(ltxt) or _JAVA_SQL_FORMAT_RE.search(ltxt):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_SQL_INJECTION",
                        rel_file,
                        lines,
                        idx,
                        "SQL_CONCAT",
                        "检测到 Java 字符串拼接或 String.format 构造 SQL 语句，存在 SQL 注入风险",
                        evidence="lang=java",
                    )
                )

    # 2. 危险反序列化
    if cfg.is_enabled("SEC_UNSAFE_DESERIALIZATION"):
        for sym, pat, msg in _JAVA_DESER_RULES:
            for m in pat.finditer(masked):
                ln = offset_to_line(line_starts, m.start())
                if not _line_hit(ln, added_lines):
                    continue
                findings.append(_make_finding(cfg, "SEC_UNSAFE_DESERIALIZATION", rel_file, lines, ln, sym, msg))
        if not _JAVA_XSTREAM_SAFE_RE.search(masked):
            for m in _JAVA_XSTREAM_RE.finditer(masked):
                ln = offset_to_line(line_starts, m.start())
                if not _line_hit(ln, added_lines):
                    continue
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_UNSAFE_DESERIALIZATION",
                        rel_file,
                        lines,
                        ln,
                        "XStream",
                        "构造 XStream 未配置 allowTypes/setupDefaultSecurity 白名单，存在反序列化 RCE 风险",
                    )
                )

    # 3. 命令注入（括号配对支持跨行与嵌套调用参数）
    if cfg.is_enabled("SEC_COMMAND_INJECTION"):
        for m, arg_raw in _iter_balanced_calls(no_comments, masked, _JAVA_CMD_EXEC_HEAD_RE):
            ln = offset_to_line(line_starts, m.start())
            end_ln = offset_to_line(line_starts, m.end() + len(arg_raw))
            if not _span_hit(ln, end_ln, added_lines):
                continue
            if _is_pure_literal_arg(arg_raw):
                continue
            findings.append(
                _make_finding(
                    cfg,
                    "SEC_COMMAND_INJECTION",
                    rel_file,
                    lines,
                    ln,
                    "Runtime.exec/ProcessBuilder",
                    "调用系统命令执行且参数含动态变量或拼接，存在命令注入风险",
                    evidence="lang=java",
                )
            )

    # 4. Spring Controller 缺鉴权注解 + IDOR 热点采集
    for tinfo in types:
        if not tinfo.has_annotation(_CONTROLLER_ANNOTS):
            continue
        class_has_auth = tinfo.has_annotation(cfg.auth_annotations)
        base_paths: list[str] = [""]
        for a in tinfo.annotations:
            if annotation_simple_name(a) == "RequestMapping":
                base_paths = extract_annotation_paths(a)
                break

        for method in tinfo.methods:
            mapping_annots = [a for a in method.annotations if annotation_simple_name(a) in _MAPPING_ANNOTS]
            if not mapping_annots:
                continue
            if not _span_hit(method.annot_start_line, method.end_line, added_lines):
                continue

            full_paths: list[str] = []
            for ma in mapping_annots:
                for bp in base_paths:
                    for mp in extract_annotation_paths(ma):
                        joined = ("/" + bp.strip("/") + "/" + mp.strip("/")).replace("//", "/")
                        full_paths.append(joined)

            is_public = bool(full_paths) and all(_is_public_path(fp, cfg.public_path_patterns) for fp in full_paths)
            method_has_auth = any(annotation_simple_name(a) in cfg.auth_annotations for a in method.annotations)

            if cfg.is_enabled("SEC_MISSING_AUTH") and not class_has_auth and not method_has_auth and not is_public:
                route_disp = ", ".join(full_paths[:2])
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_MISSING_AUTH",
                        rel_file,
                        lines,
                        method.start_line,
                        f"{tinfo.name}.{method.name}",
                        f"Controller 接口 {tinfo.name}.{method.name}（{route_disp}）在类与方法上均缺少显式鉴权注解，请确认是否存在未授权访问风险",
                        evidence=f"routes={route_disp}",
                    )
                )

            # 采集含 ID 参数的写接口供 AI 复核水平越权（IDOR），按词元边界匹配避免 valid/paid/rapid 误入
            is_write = any(annotation_simple_name(a) in _WRITE_MAPPING_ANNOTS for a in mapping_annots)
            has_id_param = any(_has_id_param_name(p.name) for p in method.params) or any(
                re.search(r"\{[^}]*\b(?:id|ids|[a-z0-9]+(?:Id|Ids|_id|_ids))\b\}", fp) for fp in full_paths
            )
            if is_write and has_id_param:
                hotspots.append({
                    "kind": "idor_candidate",
                    "file": rel_file,
                    "line": method.start_line,
                    "symbol": f"{tinfo.name}.{method.name}",
                    "note": f"按 ID 变更的写接口（{', '.join(full_paths[:2])}），供 AI 复核是否校验当前用户/租户数据归属（水平越权 IDOR）",
                })

    return findings, hotspots


def scan_python_security(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """扫描 Python 文件的 SQL 拼接、危险反序列化与命令注入。"""
    lines = split_lines_lf(source)
    no_comments = mask_python(source, mask_strings=False)
    masked = mask_python(source, mask_strings=True)
    line_starts = build_line_starts(source)
    findings: list[Finding] = []

    if cfg.is_enabled("SEC_SQL_INJECTION"):
        for m in _PY_SQL_INJECT_RE.finditer(no_comments):
            ln = offset_to_line(line_starts, m.start())
            if _line_hit(ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_SQL_INJECTION",
                        rel_file,
                        lines,
                        ln,
                        "python_sql_concat",
                        "Python 数据库执行语句使用 f-string / % / .format / + 拼接 SQL，存在 SQL 注入风险",
                        evidence="lang=python",
                    )
                )

    if cfg.is_enabled("SEC_UNSAFE_DESERIALIZATION"):
        for sym, pat, msg in _PY_DESER_RULES:
            for m in pat.finditer(masked):
                ln = offset_to_line(line_starts, m.start())
                if _line_hit(ln, added_lines):
                    findings.append(_make_finding(cfg, "SEC_UNSAFE_DESERIALIZATION", rel_file, lines, ln, sym, msg))
        for m, args in _iter_balanced_calls(no_comments, masked, _PY_YAML_LOAD_HEAD_RE):
            if re.search(r"\b(?:SafeLoader|CSafeLoader|BaseLoader)\b", args):
                continue
            ln = offset_to_line(line_starts, m.start())
            end_ln = offset_to_line(line_starts, m.end() + len(args))
            if _span_hit(ln, end_ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_UNSAFE_DESERIALIZATION",
                        rel_file,
                        lines,
                        ln,
                        "yaml.load",
                        "yaml.load 未指定 SafeLoader（或未改用 yaml.safe_load），反序列化不可信 YAML 可执行任意代码",
                    )
                )

    if cfg.is_enabled("SEC_COMMAND_INJECTION"):
        for m, arg in _iter_balanced_calls(no_comments, masked, _PY_CMD_OS_HEAD_RE):
            if _is_pure_literal_arg(arg):
                continue
            ln = offset_to_line(line_starts, m.start())
            end_ln = offset_to_line(line_starts, m.end() + len(arg))
            if _span_hit(ln, end_ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_COMMAND_INJECTION",
                        rel_file,
                        lines,
                        ln,
                        "os.system/popen",
                        "调用 os.system/popen 执行含变量的 shell 命令，存在命令注入风险",
                        evidence="lang=python",
                    )
                )
        for m, args in _iter_balanced_calls(no_comments, masked, _PY_CMD_SUBPROC_HEAD_RE):
            if not re.search(r"\bshell\s*=\s*True\b", args):
                continue
            first_arg = split_top_level(args, ",")[0].strip()
            if _is_pure_literal_arg(first_arg):
                continue
            ln = offset_to_line(line_starts, m.start())
            end_ln = offset_to_line(line_starts, m.end() + len(args))
            if _span_hit(ln, end_ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_COMMAND_INJECTION",
                        rel_file,
                        lines,
                        ln,
                        "subprocess(shell=True)",
                        "subprocess 开启 shell=True 并传入动态命令，存在命令注入风险",
                        evidence="lang=python",
                    )
                )

    return findings


def _extract_js_child_process_bindings(no_comments: str) -> tuple[set[str], set[str]]:
    """提取 JS/TS 中从 child_process 解构出的 exec/execSync 本地名集合与命名空间别名集合。"""
    bare_execs: set[str] = set()
    ns_aliases: set[str] = {"child_process"}

    for m in _JS_CP_IMPORT_NAMED_RE.finditer(no_comments):
        for part in m.group(1).split(","):
            seg = part.strip()
            if not seg:
                continue
            m_as = re.match(r"^(exec|execSync)(?:\s+as\s+([A-Za-z_$][\w$]*))?$", seg)
            if m_as:
                bare_execs.add(m_as.group(2) or m_as.group(1))

    for m in _JS_CP_REQUIRE_DESTRUCT_RE.finditer(no_comments):
        for part in m.group(1).split(","):
            seg = part.strip()
            if not seg:
                continue
            m_col = re.match(r"^(exec|execSync)(?:\s*:\s*([A-Za-z_$][\w$]*))?$", seg)
            if m_col:
                bare_execs.add(m_col.group(2) or m_col.group(1))

    for m in _JS_CP_NS_RE.finditer(no_comments):
        alias = m.group(1) or m.group(2)
        if alias:
            ns_aliases.add(alias)

    return bare_execs, ns_aliases


def scan_js_ts_security(
    rel_file: str,
    source: str,
    cfg: ReviewConfig,
    added_lines: set[int] | None,
) -> list[Finding]:
    """扫描 JS/TS 文件的 SQL 拼接、eval/new Function 与 child_process 命令注入。"""
    lines = split_lines_lf(source)
    no_comments = mask_c_like(source, mask_strings=False, allow_backtick=True)
    masked = mask_c_like(source, mask_strings=True, allow_backtick=True)
    line_starts = build_line_starts(source)
    findings: list[Finding] = []

    if cfg.is_enabled("SEC_SQL_INJECTION"):
        for m in _JS_SQL_INJECT_RE.finditer(no_comments):
            ln = offset_to_line(line_starts, m.start())
            if _line_hit(ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_SQL_INJECTION",
                        rel_file,
                        lines,
                        ln,
                        "js_sql_concat",
                        "JS/TS 中使用模板字符串 ${...} 或 + 拼接 SQL 语句，存在 SQL 注入风险",
                        evidence="lang=js/ts",
                    )
                )

    if cfg.is_enabled("SEC_UNSAFE_DESERIALIZATION"):
        for m, arg in _iter_balanced_calls(no_comments, masked, _JS_EVAL_HEAD_RE):
            if _is_pure_literal_arg(arg):
                continue
            ln = offset_to_line(line_starts, m.start())
            end_ln = offset_to_line(line_starts, m.end() + len(arg))
            if _span_hit(ln, end_ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_UNSAFE_DESERIALIZATION",
                        rel_file,
                        lines,
                        ln,
                        "eval/Function",
                        "使用 eval() 或 new Function() 执行动态代码字符串，存在代码注入/XSS 风险",
                        evidence="lang=js/ts",
                    )
                )

    if cfg.is_enabled("SEC_COMMAND_INJECTION"):
        bare_execs, ns_aliases = _extract_js_child_process_bindings(no_comments)
        # 1. 仅对从 child_process 显式解构的裸调用（无前置点号）告警，绝不误伤 pattern.exec(input)
        if bare_execs:
            bare_re = re.compile(r"(?<![.\w$])\b(" + "|".join(re.escape(b) for b in sorted(bare_execs)) + r")\s*\(")
            for m, args in _iter_balanced_calls(no_comments, masked, bare_re):
                fn = m.group(1)
                first_arg = split_top_level(args, ",")[0].strip()
                if _is_pure_literal_arg(first_arg):
                    continue
                ln = offset_to_line(line_starts, m.start())
                end_ln = offset_to_line(line_starts, m.end() + len(args))
                if _span_hit(ln, end_ln, added_lines):
                    findings.append(
                        _make_finding(
                            cfg,
                            "SEC_COMMAND_INJECTION",
                            rel_file,
                            lines,
                            ln,
                            f"child_process.{fn}",
                            f"调用 {fn}() 执行含动态变量的 shell 命令，存在命令注入风险，应改用 execFile/spawn 参数数组",
                            evidence="lang=js/ts",
                        )
                    )
        # 2. 限定接收者调用仅认 child_process 及其导入/require 的命名空间别名
        for m, args in _iter_balanced_calls(no_comments, masked, _JS_EXEC_QUAL_HEAD_RE):
            recv, fn = m.group(1), m.group(2)
            if recv not in ns_aliases:
                continue
            first_arg = split_top_level(args, ",")[0].strip()
            if _is_pure_literal_arg(first_arg):
                continue
            ln = offset_to_line(line_starts, m.start())
            end_ln = offset_to_line(line_starts, m.end() + len(args))
            if _span_hit(ln, end_ln, added_lines):
                findings.append(
                    _make_finding(
                        cfg,
                        "SEC_COMMAND_INJECTION",
                        rel_file,
                        lines,
                        ln,
                        f"child_process.{fn}",
                        f"调用 {recv}.{fn}() 执行含动态变量的 shell 命令，存在命令注入风险，应改用 execFile/spawn 参数数组",
                        evidence="lang=js/ts",
                    )
                )

    return findings
