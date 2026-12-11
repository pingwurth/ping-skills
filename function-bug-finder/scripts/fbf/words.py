"""提示词用词规则(用户的硬规则): 提示词里绝不出现「假设」。

三道关:
    banned_hits  —— authored 文本(压力语句、章程、任务说明、子代理提交的文本)
                    命中即拒: 提交校验拒收, 协议出口抛错。
    mask_banned  —— 被审代码是逐字引用的证据, 不是提示词的措辞; 若原注释含禁用词,
                    写进提示词前遮蔽成「假 设」, 原词以仓库文件为准。
    unmask_banned —— 仓库相对路径是标识符, 不是措辞: 提示词里遮蔽显示的写法, 提交落账前
                    还原成真实路径(真实路径再由出口的 mask_banned 遮蔽)。
    scan_banned  —— 递归扫描 JSON 形状的提交物, 返回命中字段路径; 标识符字段(PATH_KEYS)不扫。
    split_fences —— 按 CommonMark 数代码围栏: 判断哪些标题、围栏在提示词里是真作数的。
"""

from __future__ import annotations

import re

from . import config

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


# 拒收说明里附带的改写指引(本身不含禁用词, 所以可以进协议块)
BANNED_HINT = ("提示词里不出现这个词: 说明文字改写(可换成『前提』『默认』『若…则』); "
               "逐字引用的被审代码照提示词里的遮蔽写法写成「" + config.BANNED_WORD_MASK + "」")

# 提交物里的标识符字段: 值是仓库相对路径(file)或「路径:行」(where)。仓库路径里带提示词禁用词时
# 照收不误 —— 真实路径进不了提示词的措辞, 出口处会遮蔽; 否则这种文件里的函数永远审不了。
PATH_KEYS = ("file", "where")


def banned_hits(text: object) -> list:
    """text 里出现的禁用词列表(空 = 干净)。非字符串视为干净。"""
    if not isinstance(text, str) or not text:
        return []
    return [word for word in config.BANNED_PROMPT_WORDS if word in text]


def mask_banned(text: str) -> str:
    """遮蔽逐字引用的被审代码里的禁用词。"""
    for word in config.BANNED_PROMPT_WORDS:
        if word in text:
            text = text.replace(word, config.BANNED_WORD_MASK)
    return text


def unmask_banned(text: str) -> str:
    """mask_banned 的逆: 把遮蔽写法还原成原词, 只给标识符字段用。

    禁用词表只有一个词时还原才是确定的; 表里有多个词时它们共用同一个遮蔽写法, 不还原。
    """
    if len(config.BANNED_PROMPT_WORDS) == 1 and config.BANNED_WORD_MASK in text:
        return text.replace(config.BANNED_WORD_MASK, config.BANNED_PROMPT_WORDS[0])
    return text


def split_fences(text: object) -> tuple:
    """返回 (围栏外的文本, 是否留有没闭合的围栏)。

    围栏外的文本里, 围栏行与围栏内的行都换成空行(行数不变)。闭合的围栏要同字符、
    不短于开围栏、后面不带信息串 —— 所以内容自带的三反引号闭合不了更长的围栏。
    """
    out, fence = [], ""
    for line in str(text or "").split("\n"):
        match = _FENCE.match(line)
        if match:
            run, rest = match.groups()
            if not fence:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                fence = ""
            out.append("")
        else:
            out.append("" if fence else line)
    return "\n".join(out), bool(fence)


def scan_banned(value: object, path: str = "$", skip: tuple = ()) -> list:
    """递归找出含禁用词的字符串字段路径(用于整份提交物的拒收); skip 里的键不扫(标识符字段)。"""
    found: list = []
    if isinstance(value, str):
        hits = banned_hits(value)
        if hits:
            # 只报位置不回显原词: 拒收说明会进协议块, 回显即把禁用词发给 LLM
            found.append(f"{path}(含禁用词)")
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in skip:
                continue
            found.extend(scan_banned(item, f"{path}.{key}", skip))
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            found.extend(scan_banned(item, f"{path}[{i}]", skip))
    return found
