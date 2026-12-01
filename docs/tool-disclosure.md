# 研究工具与数据的渐进式披露

设计草案，待审阅。目标是注册一个 MCP server 后，模型就能写 Python，在 CorpCom 沙箱中导入并调用该服务的工具。这种调用方式称为 PTC（Programmatic Tool Calling）。领域目录帮助模型找到正确的 Python 入口，生成器负责按 MCP schema 生成函数和文档。已有独立函数继续使用原来的 Python 导入路径。

当前系统提示会列出每个已登记数据函数的摘要，模型通过 `read_function_doc` 读取选中函数的签名和文档。本设计将研究数据目录首次展示的粒度从函数调整到领域。下文的 MCP 服务用于说明计划中的接入方式。[现有函数目录](../src/corpcom/function_catalog.py)

## 基础工具的可见性

当前 Agent 创建时一次性注册 Bash、Python、文件、记忆等基础工具，模型从首次调用就能看到工具说明和参数。工具读取的内容可以按需展开，例如模型先看到记忆主题索引，再调用已绑定的 `read_memory` 读取正文。[工具注册](../src/corpcom/agent/runtime.py) · [工具列表](../src/corpcom/agent/tools.py)

计划接入的网页搜索与 `execute_bash` 同级，搜索入口在首轮就能直接调用。若以 Tavily MCP 提供搜索，同一服务生成的 Python 函数也可在沙箱脚本中组合使用。基础工具的直接入口只需显式绑定一次；注册普通数据 server 只生成 PTC 函数。以下三级目录用于行情、财报指标和公司披露等领域数据。

## 第一层 · 领域目录

研究数据目录初始只展示可用领域的名称和一句话说明。第一阶段规划以下三个领域，每个领域接入可用服务或函数后才进入目录。

| 领域 | 模型看到的一句话 |
| --- | --- |
| 行情 | 查询证券在指定市场和期间的价格走势。 |
| 财报指标 | 查询结构化财务报表数字，用于跨期或跨公司比较。 |
| 公司披露 | 查找公司发布的公告和定期报告，读取原文并定位出处。 |

“经营现金流是多少”选财报指标；“公司如何解释现金流变化，原话在哪一页”选公司披露。已有上下文足以回答的问题可以直接作答。

## 第二层 · 领域内有哪些服务和函数

模型展开一个领域后，收到该领域的条目。独立函数与 MCP 服务并列呈现，服务内的工具归在各自服务名下。服务按配置映射到一个或多个领域；跨领域服务沿用同一服务标识，每个领域只展示与该领域有关的工具。像 AKTools 这样通过通用工具检索不同数据集的服务，可以在多个领域引用同一组工具。

| 条目 | 领域展开后模型看到的内容 | 下一步 |
| --- | --- | --- |
| 独立函数 | 函数标识和一句话用途 | 选函数，读完整契约。 |
| MCP 服务，`summary` | 服务标识和一句话用途 | 选服务，读使用说明和相关工具清单。 |
| MCP 服务，`detailed` | 服务标识和一句话用途，下列每个相关工具的名称和一句话用途 | 可直接选工具读契约，也可先读服务说明。 |

例如，若给行情领域配置 `aktools` 为 `summary`，模型会看到以下两行。两行中的市场和数据口径决定当前问题应选哪一项。

| 类型与标识 | 用途 |
| --- | --- |
| MCP 服务 · `aktools` | 检索 AKShare 行情接口，按市场、标的和日期获取数据。 |
| 独立函数 · `market.get_price_history` | 获取指定期间的沪深股票日频前复权收盘价。 |

若将同一个 `aktools` 服务配置为 `detailed`，模型在行情目录中还能看到 `search_interfaces`（查找行情接口）、`describe_interface`（读取接口说明）和 `get_data`（按参数取数）。各工具的参数在选中时展开。

## 第三层 · 选中条目的详情

| 模型选择 | 披露内容 | 如何执行 |
| --- | --- | --- |
| MCP 服务 | 服务适用场景、已知覆盖范围、领域内工具的名称与一句话说明。 | 从中选一个工具，继续读取该工具的契约。 |
| MCP 工具 | 生成的 Python 导入语句、函数签名、参数说明、调用示例，以及服务提供的输出结构。 | 模型把导入和调用写进 Python 脚本，交给沙箱执行。生成的函数通过沙箱 MCP 客户端发起 `tools/call`，返回值留在脚本里继续计算。 |
| 独立函数 | 沿用 `read_function_doc(function_id)` 返回的 Python 导入语句、签名和完整文档，包括已记录的单位、口径与返回字段。 | 模型在现有 Python 沙箱中导入并调用该函数。 |

选中服务时先给工具清单；只有选中具体工具，才展开其完整契约。`detailed` 允许从第二层直接走到工具契约。目录和详情读取都只返回元数据。已有契约仍在当前上下文中时，可以直接复用。

## 从注册服务到沙箱调用

### LangAlpha 的实际调用链

1. 服务配置声明服务名及连接方式。发现阶段列出服务的工具，取得工具原名、说明和 schema。LangAlpha 的注册表提供工具元数据，沙箱客户端也支持在沙箱环境发现工具。[MCP 注册表](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/mcp_registry.py#L282)
2. `ToolFunctionGenerator` 按服务生成一个 Python 模块，按工具生成一个函数和一份 Markdown 文档。函数保留 Python 参数名到协议字段原名的映射，函数体调用 `_call_mcp_tool(server_name, tool_name, arguments)`。模块、文档和客户端配置一起发布到沙箱。模型看到的导入路径是 `tools.<server>`。[函数生成器](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/tool_generator.py#L188) · [沙箱工具安装](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/sandbox/tool_overlay.py#L460)
3. 执行脚本时，沙箱内的客户端按服务配置走 stdio 或 Streamable HTTP，并将结果还原成 Python 值。LangAlpha 可通过沙箱内的 supervisor 复用服务进程，也支持当前解释器直接调用。模型可以在一次代码执行中串联多次调用，只交回需要的结果。[沙箱客户端](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/src/ptc_agent/core/sandbox/mcp_client_runtime.py#L2056)

### CorpCom 的接入方案

| 环节 | 首版设计 |
| --- | --- |
| 注册 | 每个 server 配一次稳定标识、连接参数、所属领域、一句话说明和展示模式。stdio 配置容器内可用的命令及参数；HTTP 配置从容器可达的 URL 和凭证引用。新增服务无需逐函数修改 CorpCom 的注册表。 |
| 发现 | 配置生效时，用沙箱同款镜像、连接配置和网络执行发现，读完 `tools/list` 的所有分页。让目录展示和实际执行使用同一份工具清单。普通工具归入服务配置的领域；需要细分的跨领域服务可以指定工具与领域的对应关系。 |
| 生成 | 移植 LangAlpha 的函数名与参数名映射、Python 模块及文档生成逻辑。每个 server 生成 `tools/<server>.py`，每个工具生成一份带导入语句的文档。相同工具名由服务模块区分。生成后的目录可按 server 或工具读取；任何领域工具都无需逐一绑定给模型。 |
| 交付给 Docker | 将生成的 `tools/` 包、文档、客户端及连接配置作为一套产物发布。首批建议在 `execute_python` 的临时容器中只读挂载到 `/opt/corpcom-mcp`，并将它加入原有的 `PYTHONPATH`。如果以后需要在 Workspace 的常驻容器中通过 Bash 调用 MCP，可复用同一套产物。[Docker 启动逻辑](../src/corpcom/sandbox.py) · [沙箱镜像](../Dockerfile.sandbox) |
| 调用 | 模型通过 `execute_python` 执行研究代码。沙箱客户端按注册的传输方式调用：stdio 在容器内启动已配置的 server 命令，HTTP 连接远端服务。首版采用 LangAlpha 的进程内调用路径，一次脚本中可复用连接。 |
| 返回 | 函数把服务结果交还 Python。脚本可以筛选、计算或保存原始数据，按现有执行入口的约定交回摘要和产物。协议错误或工具错误应让调用方看见，不得被记成有效研究证据。 |

**注册的前提。** 通用 MCP 客户端及其依赖须随沙箱镜像提供。HTTP 服务需要容器能访问的地址；容器内的 `localhost` 指向容器自身。stdio 服务还需要它的可执行程序和依赖，镜像缺少时需安装或随服务打包。凭证只在连接时解析，生成的模块、文档和提示词只含引用。若选择把服务密钥注入容器环境，同容器的研究脚本也能读取它；需对沙箱隐藏密钥的 HTTP 服务应由受控代理代加鉴权。

**配置更新。** 首版建议在后端启动或显式重载时重新发现并生成。先生成完整目录再发布，下一次研究执行使用新目录；移除的服务或工具同时从目录、文档和可导入模块中移除。LangAlpha 的跨 Workspace 共享部署和常驻 supervisor 可在出现相应需求时单独引入。

### 一个真实工具的 PTC 示例

以下选用 LangAlpha 的 `yf_price.get_stock_history` 说明预期调用形态；CorpCom 仍需先注册该服务。脚本读取近一个月的港股日线，在沙箱中选出末条记录，只把日期、价格和币种交给后续报告。示例是研究脚本片段，使用 `execute_python` 时还需按现有约定写入结果文件。[原工具签名和返回字段](https://github.com/ginlix-ai/LangAlpha/blob/2a3145e1da05ca665c7a3d0490da7021871e7fe1/plugins/yfinance/yf_price_mcp_server.py#L212)

```python
from tools.yf_price import get_stock_history

history = get_stock_history(ticker="0700.HK", period="1mo", interval="1d")
latest = history["data"][-1]
summary = {"date": latest["date"], "close": latest["close"], "currency": history["currency"]}
```

## 披露与执行示例

| 用户请求 | 模型实际经过的路径 |
| --- | --- |
| “查茅台 2024 年经营现金流净额。” | 财报指标 → `fundamentals.get_annual_financials` 的摘要 → 函数契约 → 沙箱取数。 |
| “查腾讯控股上个月的港股日线。” | 行情 → `aktools` 服务摘要 → 服务详情 → 选用 `search_interfaces` 查接口，按需用 `describe_interface` 查数据接口参数，最后用 `get_data` 取数。这里查到的是 AKShare 数据接口；三个 MCP 工具各自的调用契约按需展开。 |
| “搜一下这家公司新产品的公开资料。” | 直接调用网页搜索基础工具，获取候选来源。 |

## 最低验收

1. 检查首次模型请求的系统提示和绑定工具列表。研究数据部分只出现领域名称、领域摘要和目录操作入口。网页搜索接入后，应与 Bash 一样在首次请求中可调用，搜索公开资料无需展开领域目录。
2. 用同一组服务分别验证两种配置。`summary` 在选择服务后显示工具清单；`detailed` 在选择领域后显示工具清单。两个路径都在选中具体工具后才出现参数 schema。
3. 分别通过 MCP 和独立函数完成一次取数。检查调用记录，目录与详情读取期间没有发起研究数据查询，执行时使用的是模型选定的服务与工具或沙箱函数。
4. 用“查现金流净额，再找年报里管理层的解释”验证同一轮可以先后展开财报指标和公司披露两个领域，回答同时给出数值口径与原文位置。
5. 首批用无需密钥的本地 stdio 测试 server 验证 PTC：仅添加服务配置、提供运行依赖，检查生成的函数文档，再通过真实的 `execute_python` 沙箱导入函数。一次 Python 执行连续调用两个工具，第二次消费第一次的返回值；核对 server 收到的原名、参数及脚本返回的摘要。接入 Streamable HTTP 时，用同一场景验证该传输方式。
6. 测试 server 增加一个工具后重载，验证新函数和文档一起出现，整个过程无需手写工具适配器。移除该工具后再重载，用新脚本确认目录和可导入函数同步消失。

## 使用首批 stdio 实现

项目根目录的 [mcp.json](../mcp.json) 已注册官方 AKTools stdio 服务。沙箱镜像为 AKTools 使用独立 Python 环境，现有研究函数仍使用项目原先固定的 AKShare 版本。从项目根目录启动后端时设置 `CORPCOM_MCP_CONFIG=mcp.json`，修改注册文件后重启后端即可更新工具目录。

领域标识为 `market`、`fundamentals`、`disclosures`。模型用 `browse_research_tools` 逐层读取目录和契约。在 `execute_python` 容器中通过 `from tools.<server> import <function>` 调用，逐工具文档位于 `/opt/corpcom-mcp/docs/<server>/`。现有独立函数沿用 `read_function_doc`。验收命令如下。

```sh
docker build -f Dockerfile.sandbox -t corpcom-sandbox:local .
CORPCOM_DOCKER_TESTS=1 .venv/bin/python -m unittest discover -s tests -p test_mcp_ptc.py -v
```
