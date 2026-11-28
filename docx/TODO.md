# TODO

待办、已知 bug 与技术债务清单。已完成条目直接删除，实现记录查 git 历史。

# 存在但不急着修复的bug

- **修复/改进轮串行防线遗留项**（主体「id 无对应性校验」已修复：三处解析方法 `BaseSparseFixRound._parse_fix_response` / `BaseDetectRound._parse_fix_response` / `_parse_confirm_response` 均已加锚点↔id 配对校验 + `BaseSparseFixRound` 相邻句相似度串行守卫 `_neighbor_serial_hit`（阈值类属性 `_serial_guard_ratio` 默认 0.8，None 关闭）；历史错位 alt（如魔王的地下要塞2 サファイア＿１６ 的 581/585/586/602）仍留在缓存待人工清理）
  - ③ 孤儿 alt 清理/对账：被取消任务遗留的 alt——正常收尾任务的修复报告已持久化并回填 cache_path（4cfc2f3a），但取消任务的报告与孤儿 alt 清理/按报告对账标记仍缺（实测グラス＿05 idx47 的 alt 为「位置异常：第N行」类元文字、グリエッタ＿12 alt174/176 含未翻译日文残留）。
  - ④ 评估回显重排换行口径是否收紧：回显等价比较对「模型照抄当前译文但重排换行」仍漏判（`utils.py canonicalize_newlines` 不折字面 `\n` 属刻意取舍），产生大量仅重排换行的 alt。
- **[测试偶发] reload 型鉴权/端点测试在 xdist 全量下偶发失败**（两起：①波二 `test_project_init_import` 的 unknown_400/init_requires_token；②波五 `test_project_init_import::test_import_requires_token` + `test_endpoint_negative::test_post_with_wrong_token_rejected`；单文件与组合跑均无法复现）。共性：这些测试类都「env 设 token + importlib.reload(_server_mod) + ThreadingHTTPServer」——嫌疑机制是 `ThreadingHTTPServer` 的 daemon handler 线程在 tearDownClass shutdown 后仍存活，与下一测试类的 reload 竞态。修法方向：统一测试 harness 等待在途 handler 线程退出（或 daemon_threads=False + shutdown(wait)），收敛进公共 fixture；再复现需抓完整断言输出定位。

# 存在且上线前必须修复的bug/值得优化项

- **新建项目向导需持续跟进新流程**
- **命令行参数持续支持和完善**
- **toast 提示覆盖不完全**（文件级开始/出错/完成 toast 已提升为全局 tracker 跨重挂去重，其余场景覆盖面待补）
- 项目中不止一处有版本号，需统一控制：0.7.0 起 `__init__.py`/`package.json`/`package-lock.json`/`tauri.conf.json` 已同步且构建脚本 preflight 全部纳入一致性校验（警告级）；`Cargo.toml`/`Cargo.lock` 仍靠发版时手工同步，构建校验未覆盖
- [发布说明] d7a5833 后，以字面 `<br>` 为换行约定的项目行为有变化（缓存与输出现在是真实换行而非 `<br>`），建议写进更新日志
- [发布说明] `gpt.chatMode: single` 已推广至修复/改进轮（fix/brfix/jpfix/banfix/improve）：此前该配置仅影响翻译轮，修复轮恒为多轮；现在 single 项目的修复轮每批也改为独立完整请求（不建立会话），token 消耗会上升，建议写进更新日志
- [发布说明] 多行输入框 Enter 插入换行统一补齐输入法防护：此前 5 处（项目设置外部信息、提示词模板×2、译文编辑器、校对页展开字段）在输入法组合中按 Enter 会误插换行，现已与其它输入框一致（组合中的 Enter 仅确认候选词）

# 未来的大更新项

- **（0.8.0 经慎重考虑延后至下下个版本）** 合并自动生成字典功能至全局分析，合并批次划分至文件元数据获取
- **（0.8.0 经慎重考虑延后至下下个版本）** 拆分超过 2000 行代码的大文件（GalTransl/mcp_tools.py 3119 行、ProjectConfigPage.tsx 2251 行、BaseEngine.py 2134 行、GenDic.py 2050 行、ReviewPage.tsx 2023 行）

# 需修复的技术债务

- `GalTransl/server.py` 是刻意的 re-export 门面：约 130 个「文件内未用」导入被测试经 `_server_mod.X` / patch 字符串消费（契约测试 SERVER_SYMBOLS 91 + SHELL 4 保护），是否收敛需单独决策（0.7.x 死导入清理时经跨模块核查确认，暂不动；其中 `load_app_settings` 经核实无任何消费方，已随波一删除）
- 后端文件存在冗余未复用代码和层次不清晰的代码，需提取公用函数并重新划分层级（0.4.6 已清理死注入链与 `/files` 兼容块，`get_file_list` 对残留文件的排除保留）
- 多个依赖存在不兼容（原项目就有，暂时无影响）：
  - Rust 侧：windows crate 0.58 与 0.61.3 双主版本并存
  - Rust 侧：HTML/CSS 解析栈新旧两代分裂
  - Python 侧开发环境与构建环境不一致：openai 2.45（开发）vs 3.37（构建环境）、httpx-aiohttp 0.1.12 vs 0.2.0、pyreqwest 0.12.0 vs 0.12.2
  - 冗余依赖：tiktoken、fasttext-predict
  - Rust 声明滞后
- 基类架构不完善，且后端文件架构不一致
- [测试卫生] 端点测试族（test_fix_report_endpoint / test_cache_recheck_all / test_reveal_endpoint 等约 8+ 个文件）在 setUpClass 写 `GALTRANSL_WORKSPACE_ROOT` 等环境变量且 tearDownClass 不清理、临时目录不 rmtree——全量并行下靠 xdist 文件亲和未暴露冲突，长期应统一收敛为公共 fixture 隔离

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
