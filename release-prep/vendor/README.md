# 离线 wheel 包

`install.sh` 只从这里安装（`--no-index`），不联网。覆盖 Python 3.8+；纯 wheel 全平台通用，**lxml 只有 Linux x86_64**（python-docx 的编译依赖，其他平台需按文末命令补下）。

重新生成（在有网的 Linux x86_64 机器上）：

```bash
cd vendor && rm -f *.whl
for v in 3.8 3.9 3.10 3.11 3.12; do
  python3 -m pip download --dest . --only-binary :all: --python-version $v tomli pytest openpyxl python-docx
done
python3 -m pip download --dest . --only-binary :all: --python-version 3.10 --platform win_amd64 colorama
rm -f tomli-*cp3*.whl   # 3.11+ 有标准库 tomllib，平台专属 wheel 没用还绑定架构
```

多版本并存（pytest 8.3/8.4/9.2、python-docx 1.1.2/1.2.0、packaging、pluggy、iniconfig、typing_extensions，以及 Python < 3.11 下 pytest 所需的 `exceptiongroup`）是有意的：pip 会按目标解释器挑兼容的那个。根 `install.sh` 将本技能装入目标项目时会自动剥离 `tests/` 及仅服务于测试的 wheel（`pytest`/`pluggy`/`iniconfig`/`packaging`/`pygments`/`colorama`/`exceptiongroup`），仅保留运行依赖 wheel。

补其他平台的 lxml（例如 Windows）：

```bash
for v in 3.8 3.9 3.10 3.11 3.12; do
  python3 -m pip download --dest . --only-binary :all: --python-version $v --platform win_amd64 lxml
done
```
