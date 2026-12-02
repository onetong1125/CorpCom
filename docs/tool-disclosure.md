# 研究工具与数据的渐进式披露

CorpCom 在系统提示中列出可用研究领域。模型用 `browse_research_tools` 展开领域、服务和工具契约，再在 `execute_python` 沙箱中导入选中的函数。通过 Python 组合调用 MCP 工具称为 PTC（Programmatic Tool Calling）。独立数据函数继续使用原有导入路径。[领域目录](../src/corpcom/mcp_ptc/catalog.py) · [独立函数目录](../src/corpcom/function_catalog.py)

## 基础工具的可见性

当前 Agent 创建时一次性注册 Bash、Python、文件、记忆等基础工具，模型从首次调用就能看到工具说明和参数。工具读取的内容可以按需展开，例如模型先看到记忆主题索引，再调用已绑定的 `read_memory` 读取正文。[工具注册](../src/corpcom/agent/runtime.py) · [工具列表](../src/corpcom/agent/tools.py)

在项目根目录的 `.env` 设置 `TAVILY_API_KEY` 并重启后端后，Agent 首轮即可调用与 `execute_bash` 同级的 `web_search(query)`。该入口在 Workspace 沙箱内调用 `tools.tavily.tavily_search`。研究脚本也可导入同一模块，例如用 `tavily_extract` 读取搜索命中的网页。Tavily 在注册文件中使用空的 `domains`，不占用研究领域。基础工具的直接入口只需显式绑定一次；注册普通数据 server 只生成 PTC 函数。以下三级目录用于行情、财报指标和公司披露等领域数据。

## 第一层 · 领域目录

研究数据目录初始只展示可用领域的名称和一句话说明。第一阶段规划以下三个领域，每个领域接入可用服务或函数后才进入目录。

| 领域 | 模型看到的一句话 |
| --- | --- |
| 行情 | 查询证券在指定市场和期间的价格走势。 |
| 财报指标 | 查询结构化财务报表数字，用于跨期或跨公司比较。 |
| 公司披露 | 查找公司发布的公告和定期报告，读取原文并定位出处。 |

“经营现金流是多少”选财报指标；“公司如何解释现金流变化，原话在哪一页”选公司披露。已有上下文足以回答的问题可以直接作答。

## 第二层 · 领域内有哪些服务和函数

模型展开一个领域后，收到该领域的条目。独立函数与 MCP 服务并列呈现，服务内的工具归在各自服务名下。服务按配置映射到一个或多个领域；同一服务在多个领域共用一份工具清单。像 AKTools 这样通过通用工具检索不同数据集的服务，可以在多个领域引用同一组工具。

| 条目 | 领域展开后模型看到的内容 | 下一步 |
| --- | --- | --- |
| 独立函数 | 函数标识和一句话用途 | 选函数，读完整契约。 |
| MCP 服务，`summary` | 服务标识和一句话用途 | 选服务，读使用说明和相关工具清单。 |
| MCP 服务，`detailed` | 服务标识和一句话用途，下列每个相关工具的名称和一句话用途 | 可直接选工具读契约，也可先读服务说明。 |

展开行情领域后，模型根据市场和价格口径选择数据源。

| 类型与标识 | 用途 |
| --- | --- |
| MCP 服务 · `aktools` | 检索 AKShare 行情接口，按市场、标的和日期获取数据。 |
| MCP 服务 · `yahoo_finance` | 通过 Yahoo Finance 查询港美股报价、复权日线及成交量。 |
| 独立函数 · `market.get_price_history` | 获取指定期间的沪深股票日频前复权收盘价。 |

若将同一个 `aktools` 服务配置为 `detailed`，模型在行情目录中还能看到 `search_interfaces`（查找行情接口）、`describe_interface`（读取接口说明）和 `get_data`（按参数取数）。各工具的参数在选中时展开。

公司披露领域注册了 `cninfo`，使用 `summary` 模式。查询“上次研究以来发布的公告”时，按披露日期调用 `search_announcements`。查询指定财年的年报时，按报告期调用 `list_reports`，再把返回的原文地址交给 `read_document`，用 `query` 定位关键词、用 `pages` 读取命中页。[上游工具参数](https://github.com/youhaozhao/cninfo-mcp/blob/main/docs/tools.md)

研究美国 SEC 申报文件时，在「公司披露」中选择 `edgartools`。先用 `edgar_search` 按公司和表格类型列出申报记录，再用目标文件的申报编号（accession number）调用 `edgar_read`。例如，读取苹果 2024 财年 10-K 中管理层对服务收入增长的解释，可指定 `sections=["mda"]`，对应年报 Item 7。后端启动前，在项目根目录的 `.env` 配置 `EDGAR_IDENTITY="姓名 联系邮箱"`；该标识随请求发给 SEC。缺少标识时仅跳过这个服务。[EdgarTools 接入说明](https://edgartools.readthedocs.io/en/latest/ai/mcp-setup/) · [苹果 2024 财年 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm)

## 第三层 · 选中条目的详情

| 模型选择 | 披露内容 | 如何执行 |
| --- | --- | --- |
| MCP 服务 | 服务适用场景、已知覆盖范围、领域内工具的名称与一句话说明。 | 从中选一个工具，继续读取该工具的契约。 |
| MCP 工具 | 生成的 Python 导入语句、函数签名、工具说明、输入 schema，以及服务提供的输出 schema。 | 模型把导入和调用写进 Python 脚本，交给沙箱执行。生成的函数通过沙箱 MCP 客户端发起 `tools/call`，返回值留在脚本里继续计算。 |
| 独立函数 | 沿用 `read_function_doc(function_id)` 返回的 Python 导入语句、签名和完整文档，包括已记录的单位、口径与返回字段。 | 模型在现有 Python 沙箱中导入并调用该函数。 |

选中服务时先给工具清单；只有选中具体工具，才展开其完整契约。`detailed` 允许从第二层直接走到工具契约。目录和详情读取都只返回元数据。已有契约仍在当前上下文中时，可以直接复用。

## 从注册服务到沙箱调用

### LangAlpha 的实际调用链

1. 服务配置声明服务名及连接方式。发现阶段列出服务的工具，取得工具原名、说明和 schema。LangAlpha 的注册表提供工具元数据，沙箱客户端也支持在沙箱环境发现工具。[MCP 注册表](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/mcp_registry.py#L282)
2. `ToolFunctionGenerator` 按服务生成一个 Python 模块，按工具生成一个函数和一份 Markdown 文档。函数保留 Python 参数名到协议字段原名的映射，函数体调用 `_call_mcp_tool(server_name, tool_name, arguments)`。模块、文档和客户端配置一起发布到沙箱。模型看到的导入路径是 `tools.<server>`。[函数生成器](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/tool_generator.py#L188) · [沙箱工具安装](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/sandbox/tool_overlay.py#L460)
3. 执行脚本时，沙箱内的客户端按服务配置走 stdio 或 Streamable HTTP，并将结果还原成 Python 值。LangAlpha 可通过沙箱内的 supervisor 复用服务进程，也支持当前解释器直接调用。模型可以在一次代码执行中串联多次调用，只交回需要的结果。[沙箱客户端](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/sandbox/mcp_client_runtime.py#L2056)

### CorpCom 的注册与启动

从项目根目录启动后端，默认读取 [mcp.json](../mcp.json)。开发者在 `mcpServers` 中增加一项并重启后端，即可发现新的 stdio 服务。服务标识用可导入的 Python 模块名。下表的 `args` 是 JSON 字符串数组，包版本固定在注册文件中。

| 包来源 | `command` | `args` 示例 |
| --- | --- | --- |
| PyPI | `uvx` | `["--from", "aktools==0.1.10", "aktools-mcp"]` |
| npm | `npx` | `["-y", "@youhaozhao/cninfo-mcp@3.0.0"]` |

EdgarTools 使用 `env UV_CONCURRENT_DOWNLOADS=2 uvx --from 'edgartools[ai]==6.5.0' edgartools-mcp` 启动。单独限制这个服务的依赖下载并发，可以在现有 Workspace 容器的进程配额内完成首次安装和调用。

每项还需设置 `type: "stdio"`、`domains` 和 `description`。领域标识为 `market`、`fundamentals`、`disclosures`。`tool_exposure_mode` 默认为 `summary`。沙箱镜像预装通用启动器和 MCP 客户端，启动器在容器内获取指定包及其依赖。首次部署这版镜像需按 README 构建一次。此后接入普通 Python 或 npm 服务只涉及注册文件。后端在临时容器中发现工具。Workspace 第一次执行时下载所需包，并将包缓存在该 Workspace 常驻容器的可写卷 /var/mcp-home 中。同一容器中的后续调用复用已安装的固定版本。新工作区、容器重建或版本升级时可能需要重新下载。每个服务的发现时限为 180 秒。挂载 MCP 目录的 Python 执行也有 180 秒，包括下载依赖、启动服务和执行研究脚本的时间。[沙箱镜像](../Dockerfile.sandbox) · [沙箱客户端](../src/corpcom/mcp_ptc/client.py)

| 后端启动时的变化 | 对应动作 |
| --- | --- |
| 新注册服务，或命令、参数发生变化（含包版本） | 在沙箱中按该配置启动服务，读完 `tools/list` 所有分页，生成该服务的产物。 |
| 缺少某服务的模块、逐工具文档或索引 | 对该服务重新发现并生成。 |
| 配置和产物均未变 | 从持久化索引加载目录，跳过发现，保留产物及其修改时间。 |
| 只改领域、摘要或展示模式 | 读取新的展示配置，复用原工具契约。 |
| 缺少 `required_env` 中任一变量（未设置、空值或纯空白） | 跳过该服务的发现与绑定，在日志中列出服务名与缺失变量名。已发布的该服务产物随本次启动移除，其他服务正常加载。补齐变量后重启，重新发现并发布。 |
| 删除服务 | 发布时移除对应模块、文档和索引。下次执行脚本时，该服务的模块已不可导入。 |

服务在 `required_env` 中列出所需环境变量的名称，值从后端环境或项目 `.env` 读取。发现容器接收该服务声明的变量；索引和启动文件仅保存名称。Workspace 中，带凭据的服务由单次执行专属的进程以独立 Linux 用户启动。Python 和 Bash 通过本次执行的本地套接字调用服务，包缓存在该容器内的私有目录。缺少变量时，模型的基础工具列表、领域目录及可导入模块都会反映这一变化。启动检查验证配置是否齐全；供应商鉴权、额度或网络错误由实际调用报告。

产物位于项目根目录的 `mcp-server/`。`current` 指向完整的当前版本，其中 `tools/<server>.py` 提供函数，`docs/<server>/<function>.md` 提供逐工具文档，`index/<server>.json` 保存供目录查询的工具契约和发现所用配置，`servers.json` 保存执行时的启动命令与参数。后端先在同一文件系统暂存变更，复用未变服务的文件，全部成功后一次切换 `current`。发现失败会报告服务名和原因，阻止本次启动，保留上次发布的目录。[启动入口](../src/corpcom/api.py) · [发现与发布](../src/corpcom/mcp_ptc/catalog.py)

Workspace 常驻容器把目录根只读挂载到 `/opt/corpcom-mcp`，其 `current` 目录加入 `PYTHONPATH`。后端发布新目录后，下一个 Python 进程即可导入新版本。模型用 `from tools.<server> import <function>` 导入；首次调用按发现时的同一份启动配置建立 stdio 会话，同一脚本后续调用复用该会话。服务结果留在 Python 中，可继续计算或按执行约定写入结果文件。[Docker 启动逻辑](../src/corpcom/sandbox.py)

### 在后端和 Docker Desktop 查看日志

后端控制台按 `server` 记录发现原因、临时容器名、工具数、发现失败原因和发布目录。原样重启会显示“复用工具目录”。每次 Workspace 执行 Python 时，后端会给出容器名和本次 `execution`。

在 Docker Desktop 打开 **Containers → corpcom-workspace-<workspace_id> → Logs**，可实时看到 MCP 服务启动、启动器输出的下载和安装进度、会话就绪，以及 `tools/call` 和耗时。客户端日志带有 `execution`，第三方进程按原样输出 stderr。命令行 `docker logs -f <容器名>` 读取相同的内容。发现阶段的容器名为 `corpcom-discover-…`，退出后自动删除，发现结果和失败原因可在后端控制台查看。

### 港美股行情的 PTC 示例

`yahoo_finance` 使用社区维护的只读 MCP，无需账户或 API Key。`get_quote` 返回报价和币种；价格可能延迟，返回值没有报价时间戳。`get_history` 使用自动复权的开高低收，按交易所当地日期返回数据，结束日期不包含在结果中。下面的沙箱脚本对比腾讯和苹果在同一个交易日的收盘价。[上游工具说明](https://github.com/benethos-hub/yahoo-finance-mcp)

```python
import json
from pathlib import Path
from tools.yahoo_finance import get_history, get_quote

summary = {}
for symbol in ("0700.HK", "AAPL"):
    history = get_history(symbol=symbol, start="2024-11-22", end="2024-11-23", interval="1d")
    row = history["rows"][0]
    summary[symbol] = {
        "date": row["date"], "adjusted_close": row["Close"], "volume": row["Volume"],
        "currency": get_quote(symbol=symbol)["currency"], "source": "Yahoo Finance",
    }
Path("result.json").write_text(json.dumps({"summary": summary, "outputs": []}))
```

## 披露与执行示例

| 用户请求 | 模型实际经过的路径 |
| --- | --- |
| “查茅台 2024 年经营现金流净额。” | 财报指标 → `fundamentals.get_annual_financials` 的摘要 → 函数契约 → 沙箱取数。 |
| “查腾讯控股上个月的港股日线。” | 行情 → `aktools` 服务摘要 → 服务详情 → 选用 `search_interfaces` 查接口，按需用 `describe_interface` 查数据接口参数，最后用 `get_data` 取数。这里查到的是 AKShare 数据接口；三个 MCP 工具各自的调用契约按需展开。 |
| “苹果在 2024 财年 10-K 中怎样解释服务收入增长？给出章节和 SEC 原文链接。” | 公司披露 → `edgartools` → 用 `edgar_search` 查 AAPL 的 10-K，选申报编号 `0000320193-24-000123`，再用 `edgar_read` 读取 MD&A。核对 Item 7 的 Services 段落是否提到广告、App Store 和云服务。 |
| “搜一下这家公司新产品的公开资料。” | 直接调用网页搜索基础工具，获取候选来源。 |

## 最低验收

1. 检查首次模型请求的系统提示和绑定工具列表。研究数据部分只出现领域名称、领域摘要和目录操作入口。配置 Tavily 后，网页搜索与 Bash 一样在首次请求中可调用，搜索公开资料无需展开领域目录。
2. 用同一组服务分别验证两种配置。`summary` 在选择服务后显示工具清单；`detailed` 在选择领域后显示工具清单。两个路径都在选中具体工具后才出现参数 schema。
3. 分别通过 MCP 和独立函数完成一次取数。检查调用记录，目录与详情读取期间没有发起研究数据查询，执行时使用的是模型选定的服务与工具或沙箱函数。
4. 用“查现金流净额，再找年报里管理层的解释”验证同一轮可以先后展开财报指标和公司披露两个领域，回答同时给出数值口径与原文位置。
5. 在项目 `mcp.json` 中加入镜像未预装的固定版本服务。启动后通过 `browse_research_tools` 读到导入语句，再通过 `execute_python` 实际调用并核对返回值。
6. 原样重启，检查后端显示“复用工具目录”，且产物目录、内容和修改时间一致。修改一个包的版本并重启，只有该服务出现“启动临时发现容器”日志。删除它并重启，检查目录、模块和文档已移除，并在沙箱验证导入抛出 `ModuleNotFoundError`。
7. 配置一个无法启动的服务，确认后端报告失败服务与原因，当前已发布目录保持原状。删除某个有效服务的一份工具文档后重启，确认只重新发现该服务并补全文件。

Docker 回归测试可以从项目根目录运行。

```sh
docker build -f Dockerfile.sandbox -t corpcom-sandbox:local .
CORPCOM_DOCKER_TESTS=1 .venv/bin/python -m unittest discover -s tests -p test_mcp_ptc.py -v
```
