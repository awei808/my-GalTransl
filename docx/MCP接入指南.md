# GalTransl MCP 接入指南（外部 Agent 调用）

> 版本：0.5.1 起提供只读检索；0.6.0 起增加受限写工具（译文字段改写批次后共 8 个）。让外部 agent
> （CodeBuddy / Claude Desktop / Cherry Studio / dsh 等 MCP 客户端）
> 检索 GalTransl 项目的术语、译文、字典与项目字典、人名表、日志与元数据，并写入路线图/元数据/项目字典、处理缓存条目（单条或同文件批量，含改写译文字段）、启停翻译任务。
> 实现见 `run_mcp_server.py`（stdio 传输）+ `GalTransl/mcp_tools.py`（23 个工具）。

---

## 1. 这是什么

外部 agent 通过标准 MCP 协议调用 GalTransl 的能力，典型用途是「核查术语译法是否统一」：

- 某术语在字典里定的译法 vs 实际译文里用的译法是否一致
- 某角色名是否已进译名表、正文用名是否与译名表一致
- 某类问题译文（残留日文、词频过高…）分布在哪些文件、哪些行

**能力边界**：12 个本地只读检索工具（含项目字典读取）不需要后端运行（直接读项目文件）；
2 个作业域查询工具（任务状态 / 模型探测）只读后端状态、不落盘；
8 个写工具（路线图 / 元数据 / 项目字典 / 缓存条目跳检 / 缓存条目备选交换 / 缓存条目译文字段改写 / 提交任务 / 停止任务）只能改项目内的指定产物，
**不提供任意路径读写、不提供命令执行、不修改程序配置**。
其中任务状态查询 / 模型探测 / 提交 / 停止这 4 个需要 GalTransl 后端在运行（作业状态只在后端进程内）。

> 0.6.0 起本 MCP 是 GalTransl 官方的 Agent 接入方式：程序本体不再内置 Agent。

---

## 2. 环境要求

运行 MCP 服务的 Python 解释器需要**同时**具备：

| 依赖 | 说明 |
|---|---|
| `mcp>=2.0,<3.0` | 已在 `requirements.txt:30-32` 声明 |
| GalTransl 的依赖 | `PyYAML` / `orjson` / `requests` 等（见 `requirements.txt`） |

本项目内已有两个可用环境，均实测通过（`initialize` 协商 + 工具清单 + 真实项目检索；
接入验收时是 11 个只读工具，**0.6.0 起为 15 个、0.6.x 起为 17 个、术语表批次起为 19 个、缓存条目批次起为 21 个、译文字段改写批次起为 22 个、修复报告批次起为 23 个（+1 只读）**）：

| 环境 | 说明 |
|---|---|
| `venv/Scripts/python.exe` | 项目虚拟环境，已安装 `mcp` **2.2.0**（推荐） |
| `C:/Python312/python.exe` | 系统 py3.12，`mcp` **2.0.0** 装在用户级 site-packages |

若用其它环境，先安装：

```
pip install "mcp>=2.0,<3.0"
```

> 不需要 GalTransl 后端（`galtransl_backend`）在运行——MCP 服务直接读取项目目录下的文件。

---

## 3. 客户端配置

### 3.1 本仓库自带（`.mcp.json`）

仓库根目录的 `.mcp.json` 已注册 `galtransl` 条目：

```json
{
  "mcpServers": {
    "galtransl": {
      "type": "stdio",
      "command": "python",
      "args": ["run_mcp_server.py"],
      "description": "GalTransl 翻译项目工具（23 个：15 只读检索 + 8 受限写入）：翻译缓存 / 原始脚本 / 字典与项目字典 / 人名表 / 日志 / 元数据 / 修复改进报告 / 路线图 / 缓存条目跳检、备选交换与译文字段改写 / 启停任务"
    }
  }
}
```

该写法依赖客户端把工作目录设为仓库根。**若客户端的工作目录不是仓库根，改用绝对路径**：

```json
"command": "C:/Python312/python.exe",
"args": ["D:/解包或汉化用/my-galtransl/my-GalTransl/run_mcp_server.py"]
```

### 3.2 CodeBuddy（用户级）

编辑 `~/.workbuddy/mcp.json`，把上面的 `galtransl` 条目并入 `mcpServers`。写入后**不会自动生效**：
到连接器管理页右上角的「自定义连接器」入口，对该 server 点「信任」才会启用。

### 3.3 Claude Desktop

编辑 `claude_desktop_config.json`（Windows 位于 `%APPDATA%\Claude\`），同样并入 `mcpServers` 后重启客户端。

### 3.4 打包版（release 便携版，无需 Python 环境）

构建脚本会把 MCP 服务一并打成单文件 exe：`release/GalTransl_{版本}_win/backend/galtransl_mcp.exe`。
客户端直接指向它即可，**不需要** 用户自备 Python 与 `mcp` 包：

```json
{
  "mcpServers": {
    "galtransl": {
      "type": "stdio",
      "command": "D:/.../release/GalTransl_0.5.1_win/backend/galtransl_mcp.exe",
      "args": []
    }
  }
}
```

打包由一键构建脚本产生：

| 路径 | 命令 |
|---|---|
| 一键构建脚本 | `python build_release_py312.py`（产 `backend/galtransl_mcp.exe` + 后端 exe；冒烟验 `initialize` 握手、`instructions` 非空、工具数口径、`instructions` 点名的约束文档随包；另产四类外置 Agent 包，见 3.5） |

> 约束文档 `skills/galtransl-mcp/SKILL.md` 随发布包复制到**程序目录**（`release/GalTransl_{版本}_win/skills/galtransl-mcp/SKILL.md`），
> 与 `instructions` 末句「完整约束见 GalTransl 程序目录下的 skills/galtransl-mcp/SKILL.md」对应；缺失会被构建的完整性校验拦下。
>
> 0.6.0 起移除了 `galtransl_mcp.spec`（连同 `galtransl_backend.spec` 一并进 `.gitignore`）：
> 两份 spec 都硬编码了绝对路径，换个机器就失效；构建脚本内的 PyInstaller 命令已覆盖同样参数
> 且用 `ROOT` 相对定位。需要手工打包时，直接照搬 `build_release_py312.py:build_mcp()` 的命令即可。

### 3.5 随构建产出的四类外置 Agent 包

主发布包之外，构建脚本在 `release/` 下同时产出（`--no-zip` 时一并跳过）：

| 包 | 内容 | 用途 |
|---|---|---|
| `GalTransl_{版本}_mcp.zip` | `GalTransl_{版本}_mcp/backend/galtransl_mcp.exe` + `skills/galtransl-mcp/SKILL.md` + `Dict/` + `translation_guidelines/`（随包提供时）+ 配置说明 | 不想解压整个程序、只接 MCP 的用户；指向 exe 即可，无需 Python |
| `GalTransl_{版本}_skill.zip` | `galtransl-mcp/SKILL.md` + README | 放进支持 Agent Skill 的客户端（如 `~/.claude/skills/`） |
| `GalTransl_{版本}_dsh-preset.zip` | 完整 dsh bundle（`package.json` / `cordis.patch.yml` / `galtransl.preset.yml` / locale / 图标 / README）+ 打包版安装说明 | dsh 桌面版一键安装；MCP 连接已改为打包版 exe 占位路径，安装前需改成自己的程序根 |
| `GalTransl_{版本}_preset-plain.zip` | 预设明文（`galtransl.preset.yml`）+ `SKILL.md` + 改写说明 | 面向**不使用 dsh**、但支持自定义预设/系统提示词的 Agent：把目录交给自己的 Agent，让它按目标格式改写 |

> dsh 预设包与预设明文包里的 `command`/`cwd` 都是**占位路径**（`C:/GalTransl/...`），不会泄露构建机路径，也不会在未改路径时误连到构建机。
> 预设明文包的 README 内含可直接粘贴给其他 Agent 的改写提示词，要求保留 persona 约束、MCP 连接与工具面边界。
>
> dsh 预设包内含**两条预设**（选择器里各占一项，每会话二选一，安装前两条的 `mcp-galtransl`
> 路径都要改）：`GalTransl Coder`——翻译助手 + 程序员，额外挂通用文件工具
> （`read`/`read_image`/`write`/`edit`），可主动给出针对程序的建议；`GalTransl 翻译助手`——
> 只做翻译、不主动给程序建议，除 MCP 工具外无文件/Shell/网页能力。两条的子代理都按
> persona 约定串行（一轮最多派 1 个）。两条预设的取舍与安全边界见 `agents/dsh-preset/README.md`。
>
> ⚠️ **H 硬门禁只拦 MCP 工具**：`GalTransl Coder` 额外挂的通用文件工具（`read`/`write`/`edit`）
> 直接读写磁盘，能绕过门禁看到或改到缓存里的成人向内容。coder 的 persona 已要求「门禁开启时不碰
> 这类文件」，但那是提示词约定；对 H 内容合规有强要求时请用 `GalTransl 翻译助手`。

---

## 4. 可用工具（23 个 = 15 只读 + 8 写入）

### 只读检索（本地 13 项免后端；作业域 2 项需后端）

| 工具 | 用途 |
|---|---|
| `galtransl_search_cache` | 检索已入库译文（原文/译文/问题/说话人），支持 4 种字段与正则 |
| `galtransl_search_scripts` | 检索原始脚本 `gt_input`，未跑过翻译也能用 |
| `galtransl_search_dict` | 检索字典词条（项目字典 + 公共 `Dict/`），可限定方向 |
| `galtransl_lookup_name` | 查译名表（`name替换表.csv/xlsx`） |
| `galtransl_search_logs` | 按关键词检索日志，返回绝对行号 |
| `galtransl_list_problems` | 列出带问题标记的缓存条目 |
| `galtransl_list_projects` | 列出可用项目（`known_projects.json` 已登记 + 工作区根下可识别的目录） |
| `galtransl_get_project_overview` | 项目概览（目标语言、每请求条数、注入块开关、流水线阶段） |
| `galtransl_read_translation_file` | 读取缓存文件条目（分页） |
| `galtransl_read_source_script` | 读取原始脚本文件条目（分页） |
| `galtransl_read_glossary` | 浏览项目字典词条（`category` = gpt 术语表 / pre 译前字典 / post 译后字典）：整表分页 / 按词筛选（原文/译名/解释任一列） |
| `galtransl_get_project_metadata` | 读元数据（globalprompt / plotroute / filemeta / batchmeta / routeanalysis） |
| `galtransl_get_job_status` | 查任务状态与实时进度摘要（阶段/百分比/worker/速度）——**需后端运行** |
| `galtransl_check_model` | 校验模型/令牌可用性——**需后端运行**；发一次真实探测请求（消耗极小额度），建议 submit_job 前调用 |
| `galtransl_get_fix_report` | 读取本次任务修复/改进报告（按文件分组：句号、旧译文→新译文、问题类型、写入位置）；不带 `file` 回文件级汇总，`file=<报告内文件名>` 回逐句明细。报告在任务收尾时生成：后端运行中返回实时快照（含进行中已采纳部分），后端未运行时读上次收尾后持久化的报告 |

### 写入（0.6.0 新增，受路径约束；其中路线图/元数据/项目字典/缓存条目译文字段另受 H 门禁）

| 工具 | 用途 | 备注 |
|---|---|---|
| `galtransl_write_route_map` | 整体覆盖写剧情路线图 | 需先读现状；mermaid 经生成侧校验；未提供字段保留旧值；**受 H 硬门禁** |
| `galtransl_save_metadata` | 原子写元数据（单文件或批量多文件） | `kind` = filemeta / batchmeta（plotroute 走 `write_route_map`，globalprompt 由流水线生成不开放写）；单条 `filename`+`entry`，批量 `items`=[{filename, entry}]（≤200 个文件，整批预检后落盘）；**受 H 硬门禁** |
| `galtransl_write_glossary` | 按词条增改 / 删除项目字典（`category` = gpt 术语表 / pre 译前字典 / post 译后字典） | `mode` = upsert（按 src 匹配，原地更新或追加）/ delete；`file` 必填；保留原注释与行尾，未登记文件自动登记进对应清单；**不做整体覆盖**；**受 H 硬门禁** |
| `galtransl_mark_skip_check` | 标记 / 取消缓存条目的「跳过问题检查」（`skip` 默认 true）；单条 `index`，批量 `indexes`（同文件 ≤500 条） | 只改 `skip_check` 标志位并按保存同口径**整份文件重检**问题标注与 `post_dst_preview`，**不改译文**；批量只读一次文件、只重检一次、只生成一份快照，单条失败（index 不存在）记入 `failed` 不阻断其余条目；**不受 H 门禁约束**（H 区间条目的标志位同样可改）；翻译任务运行中拒绝写入；任务**被取消或失败**后约 30 秒内也拒绝（后端正在合并增量缓存）；后端不可达时放行，返回体 `job_check` 会注明 |
| `galtransl_swap_alt_translation` | 交换缓存条目的备选译文（`alt_dst`）与当前译文（`pre_dst`）；单条 `index`，批量 `indexes`（同文件 ≤500 条） | 语义与校对页「交换备选」一致，**只对调既有文本**（故对调 H 区间条目的既有译文属允许操作，**不受 H 门禁约束**）；仅当条目有 `alt_dst` 时可用（无备选的条目在批量下记入 `failed`）；翻译任务运行中拒绝写入；任务**被取消或失败**后约 30 秒内也拒绝；后端不可达时放行，返回体 `job_check` 会注明 |
| `galtransl_update_translation_entry` | 改写缓存条目的可写译文字段（`fields` 支持 `pre_dst` / `proofread_dst` / `alt_dst`）；单条 `index`+`fields`，批量 `entries`=[{index, fields}]（同文件 ≤500 条） | 与校对页编辑保存同口径：新值按 `\n` 归一，改后整份文件重检 `problem`/`post_dst_preview`（批量只重检一次）；`proofread_dst`/`alt_dst` 传空串清除该字段，`pre_dst` 传空串表示未翻译；未列出的字段不动；单条失败记入 `failed`，但**H 门禁命中任一条目即整批拒绝**；翻译任务运行中/刚结束时拒绝；后端不可达时放行并注明 `job_check` |
| `galtransl_submit_job` | 提交翻译任务 | **需后端运行**；会真实消耗 API 额度，仅在用户明确要求时调用；无内容写入，无门禁 |
| `galtransl_stop_job` | 停止项目当前任务 | **需后端运行**；无任务时 409；无内容写入，无门禁 |

写入工具的边界：只能改项目内的指定产物，**无任意路径写、无命令执行、不改程序配置**。
8 个写工具**均**走路径白名单（`_require_write_project_dir`，见 §8）；其中 `write_route_map` / `save_metadata` / `write_glossary` /
`update_translation_entry` 经 `enforce_h_gate` 做 H 拦截，另 4 个（缓存条目标记/交换、任务启停）不引入新文本、**无门禁检查**——口径见 §8。
写工具**下发时不含 `read_only_hint`**（`kind=write` → 空 annotations），客户端会按写操作征询用户确认。

所有工具都需要 `project_dir`（项目根目录绝对路径）。工作流建议见 `skills/galtransl-mcp/SKILL.md`。

---

## 5. 联调记录（实测）

本机实测（探针脚本直连 stdio，非推测）：

| 步骤 | 结果 |
|---|---|
| `initialize` | 返回 `protocolVersion: 2025-06-18`、`capabilities.tools`、`serverInfo{name: galtransl}` |
| `notifications/initialized` | 无响应（通知不产生响应，符合协议） |
| `tools/list` | 0.5.1 时返回 **11** 个工具；0.6.0 增至 **15** 个（+4 写工具）；0.6.x 增至 **17** 个（+2 作业域只读：任务状态 / 模型探测）；术语表批次增至 **19** 个（+1 只读 +1 写）；缓存条目批次增至 **21** 个（+2 写）；译文字段改写批次增至 **22** 个（+1 写）；修复报告批次增至 **23** 个（+1 只读：修复/改进报告），`inputSchema` 合法 |
| `tools/call` → `galtransl_get_project_overview` | 在真实项目上正确读出 `language: zh-cn`、`numPerRequestTranslate: 16`、`translation_guideline` 等 |
| `tools/call` → `galtransl_search_scripts` | 在真实项目上成功命中「クルト」及其所在文件与 index |
| `tools/call` → 未知工具 | 返回 `isError: true` + 「未知工具」文案，**协议连接未中断** |

---

## 6. 连接状态探测（前端指示灯的判定依据）

MCP 服务是**按需拉起的独立进程**，后端无法直接感知其存活，故采用**心跳文件**方案：

1. MCP 进程启动时在**程序目录**写入 `mcp_status.json`（含 `pid` / `tools` / `started_at` / `updated_at`），
   之后每 30 秒刷新一次 mtime；正常退出时删除。
2. 后端提供只读端点 `GET /api/mcp-status`，读该文件并**按 mtime 新鲜度**判定：
   90 秒内有刷新 → `available: true`；否则（含进程被强杀留下的残留文件）→ `false`。
3. 前端顶部指示灯据此显示：**绿 = 当前有外部 agent 连着；灰 = 无**。

⚠️ **不用 `pid` 判存活**：本机实测 `venv/Scripts/python.exe` 是 launcher stub，会 spawn 真实解释器
（`Popen.pid` 与进程自报 pid 不同），跨进程 pid 校验不可靠；mtime 新鲜度才是可靠判据。

响应示例：

```json
{
  "available": true,
  "path": "D:\\...\\mcp_status.json",
  "pid": 34964,
  "tools": 23,
  "started_at": "2026-09-22T15:07:56+00:00",
  "updated_at": "2026-09-22T15:07:56+00:00",
  "age_seconds": 0.8,
  "stale_after_seconds": 90.0
}
```

---

## 7. 故障排查

| 现象 | 原因与处理 |
|---|---|
| 客户端里看不到 `galtransl` 工具 | 检查配置 JSON 语法；CodeBuddy 需在连接器管理页对自定义连接器点「信任」 |
| 工具报「未知工具」 | 客户端缓存了旧的工具清单，重启客户端 |
| 报 `ModuleNotFoundError: mcp` | 该 Python 环境没装 `mcp`（见 §2），或 `command` 指向了错误的解释器 |
| 报 `project_dir 不存在或不是目录` | 传的是相对路径或含 `~`；必须用绝对路径 |
| 搜索没有结果 | 项目没跑过翻译时用 `galtransl_search_cache` 必然为空 → 改用 `galtransl_search_scripts` |
| 结果被截断 | 返回体 `truncated: true` 且 `total` 大于返回条数 → 加 `regex` 收窄或提高 `max_results` |

---

## 8. 安全说明

- 服务仅在本机以 stdio 子进程方式运行，**不监听任何网络端口**。
- **路径边界要说清**：
  - 读取文件时经 `safe_under_project` 做归属校验（拒绝 `../` 与绝对路径），
    `save_metadata` / `write_route_map` 的 `filename` 也经穿越校验。
  - **写工具有路径白名单**：8 个写工具硬校验 `project_dir` 是「可识别的 GalTransl 项目」
    （目录下确实存在 `config.inc.yaml` 或 `config.yaml`），否则拒绝执行。这挡住了
    「把 `project_dir` 指向仓库根/系统目录后落盘」这类误用。
  - **只读工具不硬拦**：仅要求目录存在，非法项目时在返回体给出 `project_dir_valid: false`
    与 `project_dir_hint`（只告警不阻断），以免破坏「指向父目录批量查看」等既有用法。
- **H 内容**：
  - **读路径未做 H 门禁过滤**（只读工具会原样返回 H 原文/译文），需由 agent 自行遵守 `skills/galtransl-mcp/SKILL.md` §1 的约束。
  - **内容写入类写工具已做硬门禁**：`write_route_map` / `save_metadata` / `write_glossary` / `update_translation_entry` 会检查目标缓存文件是否落在 H 区间
    （复用校对界面同源的 `_resolve_cache_h_ranges`）与待写入文本是否命中项目 H 词库
    （`forbiddenDictH`，走与问题重建相同的 `_load_rebuild_deps` 链路），命中即**拒绝写入并返回错误**，不落盘。
  - **门禁只覆盖上述 4 个工具**：`mark_skip_check` / `swap_alt_translation` 只在已有文本之间改标志位或对调
    （不引入新文本），故不调 `enforce_h_gate`——**H 区间条目的标志位与既有译文仍可被改动**，其中对调备选译文属允许操作，
    不是门禁失效；`submit_job` / `stop_job` 无内容写入。agent 侧别把「任何写入都有 H 兜底」当事实。
  - ⚠️ **门禁是 fail-open 的**：判定不了就放行。项目**未配置 H 词库**或**尚无批次元数据**时，
    两个维度都判为「非 H」，上述 4 个工具**实际不会拦截**。故门禁不能当作「H 一定被挡住」的保证。
- **写工具的能力边界**：仅 8 个写工具，各自只能改项目内指定产物（路线图 / 元数据 / 项目字典 / 缓存条目标志位、备选译文与译文字段 / 任务启停）；
  无任意路径写、无命令执行、不改程序配置。写工具不下发 `read_only_hint`，客户端会按写操作征询用户确认。
- 服务进程读得到项目目录下的一切文件（包括日志），请只把 `project_dir` 指向自己的翻译项目目录。
- `submit_job` / `stop_job` 经 HTTP 回到 `127.0.0.1:12333`（可用 `GALTRANSL_BACKEND_URL` 覆盖），
  沿用 `GALTRANSL_API_TOKEN` Bearer 鉴权；这是「作业状态只存在于后端进程内」导致的必要例外。
