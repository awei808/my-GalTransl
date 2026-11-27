# TODO

待办、已知 bug 与技术债务清单。已完成条目直接删除，实现记录查 git 历史。

# 存在但不急着修复的bug

- **子目录输入文件的批次元数据键口径不一致（basename vs 扁平化路径）**
  - 位置：写入侧 `GalTransl/Frontend/llm_runtime.py` 的 `_run_meta_worker_pool`（按 basename 存）；读取侧 `GalTransl/Backend/ForGalJsonTranslate.py` 的 `_resolve_batch_metadata`（按传入名查，剥 `_N` 后缀，不做 `-}` 还原）
  - 要点：翻译/后处理传入的是「相对路径 + 分隔符替换为 `-}`」的扁平名，批次元数据却按 basename 存；单层级目录两者恰好相同，含子目录时读取侧全部落空。
  - 影响：带子目录项目里 `[batch_metadata]` 区间指导与 tonecheck 色彩标注全程为空（各自走降级路径，行为安全）；无报错无 WARNING，只有 DEBUG `batchmeta=✗` 可见，易误判为「模型没生成标注」。
  - 修复方向（未实施）：统一键口径——写入改存扁平化名，或读取侧做 `-}` → 分隔符双向还原（可复用 `_resolve_display`/`cache_file_display_map` 逻辑）；需兼容既有项目的旧键（两种键都尝试命中）。
- **修复/改进轮串行防线遗留项**（主体「id 无对应性校验」已修复：三处解析方法 `BaseSparseFixRound._parse_fix_response` / `BaseDetectRound._parse_fix_response` / `_parse_confirm_response` 均已加锚点↔id 配对校验 + `BaseSparseFixRound` 相邻句相似度串行守卫 `_neighbor_serial_hit`（阈值类属性 `_serial_guard_ratio` 默认 0.8，None 关闭）；历史错位 alt（如魔王的地下要塞2 サファイア＿１６ 的 581/585/586/602）仍留在缓存待人工清理）
  - ③ 孤儿 alt 清理/对账：被取消任务遗留的 alt——正常收尾任务的修复报告已持久化并回填 cache_path（4cfc2f3a），但取消任务的报告与孤儿 alt 清理/按报告对账标记仍缺（实测グラス＿05 idx47 的 alt 为「位置异常：第N行」类元文字、グリエッタ＿12 alt174/176 含未翻译日文残留）。
  - ④ 评估回显重排换行口径是否收紧：回显等价比较对「模型照抄当前译文但重排换行」仍漏判（`utils.py canonicalize_newlines` 不折字面 `\n` 属刻意取舍），产生大量仅重排换行的 alt。
- **[测试偶发] `test_project_init_import` 两用例在 xdist 全量下偶发失败**（`test_import_unknown_project_400` / `test_init_requires_token`，4 次全量出现 1 次；单文件跑与跨文件组合跑均无法复现）。嫌疑：part2 e2e 曾提交真实 dump-name 后台任务线程跨测试类存活（该 POST 用例已跳过），再复现需抓完整断言输出定位。

# 存在且上线前必须修复的bug/值得优化项

- 考虑合并自动生成字典功能至全局分析，合并批次划分至文件元数据获取
- 输入框代码不复用，需优化
- **新建项目向导需持续跟进新流程**
- **命令行参数持续支持和完善**
- **toast 提示覆盖不完全**（文件级开始/出错/完成 toast 已提升为全局 tracker 跨重挂去重，其余场景覆盖面待补）
- `GalTransl/Backend/context.py` 的 `ensure_global_prompt_loaded`（:20 起）无锁：if 后为同步段、无 await，多 worker 共享同一 ForFileMetaData 实例（LLMTranslate.py 创建单实例），依赖「同步段内无 await 不切换协程」不变式。存量问题，非本次改动引入。
- 项目中不止一处有版本号，需统一控制：0.7.0 起 `__init__.py`/`package.json`/`tauri.conf.json`/`Cargo.toml` 已同步且构建脚本校验前后端一致（警告级），但 `desktop/package-lock.json` 仍漂移（0.6.1），且校验不含它
- [发布说明] d7a5833 后，以字面 `<br>` 为换行约定的项目行为有变化（缓存与输出现在是真实换行而非 `<br>`），建议写进更新日志
- [发布说明] `gpt.chatMode: single` 已推广至修复/改进轮（fix/brfix/jpfix/banfix/improve）：此前该配置仅影响翻译轮，修复轮恒为多轮；现在 single 项目的修复轮每批也改为独立完整请求（不建立会话），token 消耗会上升，建议写进更新日志
- MCP 的 `list_projects` 只枚举 workspace 根，建在自定义位置的项目不会出现在该工具列表里（UI 不受影响）
- 各阶段的独立 API 页应放在 API 设置页；独立 API 后的可用性检测逻辑不完善

# 分端待办（后端 / 前端 / 跨端）

## 后端（GalTransl/server_handlers_*）

## 前端（desktop/src/pages/review）

- [ ] **cacheWatcher 自动刷新 effect 为死代码，剩余动作是删除**（`ReviewPage.tsx` 约 911-930 行）：语义已查清——翻译校对模式有意禁用自动重载（避免保存后后端广播触发整表刷新闪烁，改由手动「刷新」按钮），元数据文件的外部刷新由 metadata effect 的 cacheVersion 追踪处理；但两道守卫（translate 提前 return + `modeInfoOf(file).mode !== "translate"` return）作用在同一 `activeFilePath` 上仍互相矛盾，`ReviewMode` 只有 translate/metadata 两种，任何路径都到不了 `loadFile`——整个 effect 不可达，确认无保留价值后直接删除即可。
- [ ] **modeInfoOf 分类表不认识 `gendic_cache/`、`aftertrans_cache/` 目录**（`ReviewPage.tsx` `modeInfoOf`）：后端 `_build_cache_tree`（server_cache.py）已把这两个目录下的文件标记 `is_metadata: true`（侧栏按元数据样式展示），但前端 `modeInfoOf` 分类表仍只有 pass0/1/2 与 route_analysis，这类文件被默认判为 translate 模式；点击会误入 `loadFile`，单对象 JSON 以字典形状 entries 走 `snapshotKey` 的 `list.map` 有 TypeError 风险。需在分类表补充对应目录（或对不可编辑目录做入口屏蔽），使后端标记与前端判定一致。

## 跨端（翻译后端展示元数据）

- [ ] **翻译后端展示元数据收口到后端**：引擎的「中文短名 / 分组 / 组内顺序」散在前端两张表——`desktop/src/lib/engineDisplay.ts`（ENGINE_LABELS / ENGINE_HINTS / ENGINE_GROUPS / ENGINE_ORDER）与 `desktop/src/pages/routeAgent/plan.ts` 的 `INSTRUCTIONS`；同一引擎两处叫法不一致（ForSemCheck：语义检测 vs 语义复核；ForJPResidue：残留日文修复 vs 残留修复），而 `/api/translators` 只下发「引擎名 + 一段长描述」。建议在 `GalTransl/__init__.py` 的 `TRANSLATOR_SUPPORTED` 每项补 `label`/`group`/`order`，经 `/api/translators`（`server_handlers_root.py`）下发，`engineDisplay.ts` 只留派生逻辑，routeAgent 指令标签引用同一来源——新增引擎只改后端一处，对齐 pipeline_stages「后端唯一真源 + 前端派生」的做法。注意：新增字段是 `{name, description}` 的向后兼容增量，需同步 `api/types.ts` 的 `TranslatorOption` 与字段缺失回退口径，并把两侧测试改为直接校验载荷。
- [ ] **隐藏引擎清单在后端与测试间重复**：`tests/test_engine_display_consistency.py` 的 `_HIDDEN_EXTRA` 与 `server_handlers_root.py` 中 `/api/translators` 的内联 `_hidden_translators` 是同一份口径的两处抄写（工具引擎已 import `UTILITY_ENGINES` 共用），后端新增隐藏引擎时测试会误报。建议提为后端常量（`GalTransl/__init__.py` 或 `UtilityEngines.py`）供两侧 import，收进上一条的元数据下发改动里。

# 未来的大更新项

# 需修复的技术债务

- `GalTransl/server.py` 是刻意的 re-export 门面：约 130 个「文件内未用」导入被测试经 `_server_mod.X` / patch 字符串消费（契约测试 SERVER_SYMBOLS 91 + SHELL 4 保护），是否收敛需单独决策（0.7.x 死导入清理时经跨模块核查确认，暂不动；其中 `load_app_settings` 经核实无任何消费方，已随波一删除）
- 后端文件存在冗余未复用代码和层次不清晰的代码，需提取公用函数并重新划分层级（0.4.6 已清理死注入链与 `/files` 兼容块，`get_file_list` 对残留文件的排除保留）
- 多个依赖存在不兼容（原项目就有，暂时无影响）：
  - Rust 侧：windows crate 0.58 与 0.61.3 双主版本并存
  - Rust 侧：HTML/CSS 解析栈新旧两代分裂
  - Python 侧开发环境与构建环境不一致：openai 2.45（开发）vs 3.37（构建环境）、httpx-aiohttp 0.1.12 vs 0.2.0、pyreqwest 0.12.0 vs 0.12.2
  - 冗余依赖：tiktoken、fasttext-predict
  - Rust 声明滞后
- 输入框换行逻辑未提取成公用代码
- 存在多个超过 2000 行代码的文件
- 基类架构不完善，且后端文件架构不一致

# 已知但不打算修复的问题

- 文件读取和写入默认不鉴权，任意路径读写。原因：原项目既有；后端只绑 127.0.0.1 + CORS 白名单，远程攻击面小。
- API 密钥明文显示。原因：原项目既有；只有本机被恶意入侵或主动分享项目配置才会泄漏。
- 开启动态句数 + 多 worker 时，多轮翻译后端动态句数调节失真

# 提示词相关

- **规定 AI 的立场，本质上就是为它设定一个清晰的"翻译目的"。核心方法是在 Prompt 中明确以下几点：**

明确目标受众（为谁译）：在 Prompt 的开头就指明目标群体，例如："你是一位专业的游戏本地化专家，请将以下日文视觉小说文本翻译成简体中文，目标受众是中国大陆的年轻二次元玩家。"

定义翻译风格（怎么译）：提供风格指南，甚至角色设定资料。例如："请采用轻松、口语化的现代汉语风格，保留'学长'、'学姐'等日式校园称呼。男主角'桐人'的语气要冷淡简洁，女主角'亚丝娜'则要温柔礼貌。"

设定具体约束（有哪些限制）：明确技术或内容上的要求。例如："请确保所有译文能适配每行最多 15 个汉字的对话框。保持所有人名、地名、技能名前后统一，术语表见附录。"

提供参考样例（照这个译）：给出 1-2 句你理想中的译文作为示例，让 AI 迅速理解你对"信达雅"的平衡点，这比抽象的描述更有效。

明确禁止事项（别这么译）：直接告诉 AI 什么不能做，例如："禁止使用网络流行语或梗"、"禁止添加原文没有的解释性文字"。
