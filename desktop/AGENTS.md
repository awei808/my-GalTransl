# my-GalTransl 前端手册（desktop/）

本文件是桌面端（Tauri 2 + SolidJS）架构与开发手册，与代码同目录维护。全局硬性规则见仓库根 `AGENTS.md`。后端 HTTP 端点定义**唯一归属** `GalTransl/AGENTS.md`「API 接口文档」，本文件不复制端点表。改动页面/store/API 封装/Tauri 壳时同步更新本文件。

## 目录职责

| 目录 | 职责 |
|---|---|
| `src/pages/` | 页面视图：home（首页）、translate（翻译控制台）、review（校对审核）、settings（设置：程序级设置 + 「大阶段独立 API 接入」卡片（common.stageBackends，随当前项目 config 保存、变更即写回，含 /check-stage-models 逐阶段可用性检测））、project-config（项目配置）、wizard（新建项目向导 5 步）、dictionary（字典）、logs（日志）、backends（API 配置）、plugins（插件）、prompts（提示词模板）、mcp（MCP 服务与门禁：H 门禁开关 + 工具逐个开关，主设置页仅留入口）、routeAgent（路线图工作台：RouteMapViewer/RunPanel，指令展示名经 plan.ts `instructionLabel` 引用 `/api/translators` 的 label，清单缺失回退引擎名） |
| `src/components/` | 布局组件：TitleBar/ActivityBar/SidebarPanel/MainArea/StatusBar，及 toast/confirm 弹窗宿主、icons |
| `src/lib/api/` | HTTP API 层：`client.ts`（请求封装/后端 URL/token/项目 ID 编解码）、`project.ts`/`general.ts`（各 API 函数）、`types.ts`（TS 类型）、`preferences.ts`（localStorage 偏好） |
| `src/stores/` | SolidJS store 状态管理：`appStore`（全局状态+导航）、`undoStore`（校对撤销/重做）、`confirmStore`/`toastStore`/`logStore` |
| `src/lib/cacheWatcher.ts` | 缓存文件夹轮询监控（3s），驱动文件树/问题侧栏刷新 |
| `src/lib/replaceEntries.ts` | 缓存查找替换的前端字段口径（`dst`/`all`）与替换逻辑 |
| `src/lib/reviewModes.ts` | 校对页「打开文件 → 模式分类」纯函数（`ReviewMode`/`modeInfoOf`）：translate/metadata/blocked 三类，按路径判定；ReviewPage re-export 维持既有引用面，SidebarPanel 文件树 tooltip 与其同口径（is_metadata 徽标仍由后端树标记驱动） |
| `src/lib/settings-taxonomy.ts` | 设置页统一分类表：项目设置（`PROJECT_SETTINGS_TAXONOMY`）与程序设置（`APP_SETTINGS_TAXONOMY`）的一二级分组真源，声明顺序即渲染顺序，漏归键落「未归类设置」兜底组并 console.warn；归组正确性由 `__tests__/settingsTaxonomy.test.ts` 锁定。「大阶段独立 API」（stageBackends）卡片不在此表（已迁至程序设置页，通用列表经 isOmittedFromList 跳过 common.stageBackends.*） |
| `src/lib/afterTranslation.ts` + `src/components/AfterTranslationOrderEditor.tsx` | 阶段 8 后处理有序数组的类型/编辑逻辑与项目配置页顺序编辑器；同一后端允许多次出现（多个 fix 实例各有独立问题类型组合，「＋ 再添加」追加）；可选质检组含 fluency（AI 通顺检测）等（本地 N-gram 语域检测已于 0.7.0 下线，选项与问题类型一并移除），问题列表展示经 `problems.ts` 动态解析自动兼容新类型名 |
| `src/lib/pipelineSteps.ts` + `src/lib/orderedEntryList.ts` + `src/components/PipelineStepsEditor.tsx` | 完整流水线自定义步骤（`internals.pipeline.steps` 有序列表）的解析/校验/开关键同步、数字框交互公共实现（两编辑器共用）与阶段顺序编辑器（项目设置页固定卡片 + 新建向导；手写译后步骤只展示可排序/移除） |
| `src/lib/engineDisplay.ts` + `src/components/BackendPicker.tsx` | 翻译后端下拉的展示派生逻辑与交互封装（搜索 + 分组 + 键盘）。中文短名/分组/组内顺序唯一真源在后端（`/api/translators` 下发 `label`/`group`/`order`，端点定义见 GalTransl/AGENTS.md），本文件只做派生与回退（短名回退引擎名、说明回退长描述、分组归「其它」，旧后端缺字段不崩），本地仅保留 ENGINE_HINTS 单行短说明表与分组显示名；选项值始终是引擎名，不改变提交任务与模型检测的口径。载荷覆盖度由根目录 `tests/test_engine_display_consistency.py` 锁定，派生行为由 `__tests__/engineDisplay.test.ts` 锁定 |
| `src/lib/previewSelection.ts` | 翻译控制台「结果预览」的选取口径（纯函数）：选中 worker 板块优先 → 公共 key "-1"（非 worker 上下文后端）→ 首条可用预览 |
| `src/lib/textareaNewline.ts` + `src/components/MultilineTextarea.tsx` | 受控 textarea「Enter 在光标处插入换行」公用逻辑（纯函数 + 组件，0.7.x 从 wizard/项目设置/提示词模板/字典/校对页 8 处内联实现收敛）：preventDefault + 手动插入 + rAF 恢复光标，含输入法 isComposing 防护（组合中 Enter 是确认候选词）；`onInput` 统一为值回调，其余属性透传。展示口径（`toVisibleNewlines`，reviewUtils）与自适应高度（CSS field-sizing）不在其职责内。行为由 `__tests__/textareaNewline.test.ts` 与 `__tests__/multilineTextarea.test.tsx` 锁定 |
| `src/components/FixReportPanel.tsx` | 翻译控制台「修复报告」标签页：按文件分组折叠展示本次任务修复/改进明细（每条含旧译文→新译文、问题类型、写入位置徽标），数据来自 `project.ts` 的 `fetchProjectFixReport`（端点定义见 GalTransl/AGENTS.md `/fix-report`）；任务完成转换时拉取并 toast 摘要，条目点击跳校对页（`entry.cache_path || filename` 作为 activeFilePath，并显式置 `sidebarOpen/sidebarTab:"explorer"` 展开文件侧栏 + `reviewJumpToIndex` 定位该句），样式复用 `part01.css` 的 `problem-*` 分组类 + `fix-report-*` 条目类；后端 chip 短名经传入的 `translators`（`/api/translators` 的 label）解析，清单未载回退引擎名 |
| `src/lib/usePageAutosave.ts` | 页面卸载自动保存统一骨架 |
| `src/lib/globalSave.ts` | 全局保存注册表：Ctrl+S / 菜单「保存」统一入口（页面注册 `save` 函数，未注册视图提示无可保存内容） |
| `src/lib/customBackground.ts` + `src/styles/custom-background.css` | 自定义背景图设置与样式 |
| `src-tauri/` | Rust 侧：后端生命周期管理 + Tauri command（`ensure_backend_ready` 等） |

## 前端架构

- **框架**：SolidJS（`solid-js`）+ `solid-js/store` 状态管理（非 React）
- **路由**：无 URL 路由，`MainArea` 用 `Switch`/`Match` 基于 `appState.activeView` 切换视图（视图清单与 `MainArea` 的分支一致：`home`、`translate`、`review`、`settings`、`new-project`、`logs`、`dict`、`backend-profiles`、`plugins`、`prompt-templates`、`mcp`、`project-config`、`route-agent`；`@solidjs/router` 虽在依赖中但未使用）
- **API 通信**：`src/lib/api/client.ts` 的 `apiRequest<T>()`（30s 超时、可选 Bearer token、项目 ID base64 编解码）；Tauri 侧 `invoke("ensure_backend_ready")` 管理后端进程生命周期
- **状态管理**：`appStore`（全局：视图/项目/连接/侧边栏/缓存树）、`undoStore`（校对撤销重做）、`confirmStore`/`toastStore`/`logStore`
- **主题与外观**：浅色/深色 × 扁平/鲜艳双风格（`theme.ts` + `styles/tokens.css` 设计令牌）；支持自定义背景图（`customBackground.ts` + `custom-background.css`）
- **自动保存**：页面卸载自动保存统一骨架 `usePageAutosave.ts`（配合显式保存按钮）
- **校对页顶部工具栏**：两行分组——第 1 行「文件身份 + 状态 + 动作」（翻译/元数据两种模式共用，元数据模式不渲染第 2 行），第 2 行「筛选 + 跳转」（仅翻译校对模式）。行高与控件统一高度集中在 `styles/part03.css` 的 `.review-toolbar` 一组变量（`--review-ctl-h` 控件高 / `--review-row-main-h`、`--review-row-filters-h` 两行行高），筛选控件度量在 `styles/part01.css` 同取 `--review-ctl-h`（工具栏外回退同值，供问题检测侧栏复用）。结构契约见 `__tests__/reviewToolbarLayout.test.tsx`
- **测试**：Vitest + jsdom + `@solidjs/testing-library`
- **代码质量**：ESLint（`eslint-plugin-solid`，`no-explicit-any: error`）+ Prettier

## 全局快捷键（App.tsx `handleGlobalKeyDown`）

| 快捷键 | 功能 | 作用域 |
|---|---|---|
| Ctrl+F | 当前文件内查找（校对页监听 `galtransl:find-in-file` 事件） | 全局（浮层在校对页呈现） |
| Ctrl+H | 打开查找替换侧边栏 | 全局 |
| Ctrl+B | 切换侧边栏 | 全局 |
| Ctrl+S | 全局保存注册表（`globalSave.ts`）：调用当前视图注册的保存入口（review/dict/project-config/backend-profiles/prompt-templates/wizard currentStep≥3 各步）；未注册视图提示「当前页面没有可保存的内容」 | 全局 |
| Ctrl+Z / Ctrl+Y | 校对审核页撤销 / 重做 | 仅校对审核页 |

## Tauri Rust 命令（IPC `invoke`，非 HTTP）

| 命令 | 参数 | 说明 |
|---|---|---|
| `ensure_backend_ready` | `{hideConsole, timeoutMs}` | 检测 12333 端口，未监听则拉起 Python 后端 |
| `open_folder` | `{path}` | 系统资源管理器打开目录 |
| `reveal_file` | `{path}` | 定位并高亮文件 |

> 注：文件读写类命令（`create_dir`/`write_text_file`/`copy_files`）已移除。项目创建/导入统一走后端 `/api/projects/init` 与 `/import`，前端日志统一走 `/api/log`。

## 关键依赖项

完整清单以 `desktop/package.json` 为准：`solid-js` ^1.9（UI 框架 + store）、`@tauri-apps/api` ^2.10 + `plugin-dialog`/`plugin-shell`（Tauri 2 桌面壳）、`vite` ^5 + `vite-plugin-solid`（构建，dev server 绑定 127.0.0.1:1420）、`mermaid` 11（路线图渲染 `PlotRoutePanel`）、`dompurify`（富文本消毒）；测试链 `vitest` + `jsdom` + `@solidjs/testing-library`；质量链 `eslint`（`eslint-plugin-solid`）+ `prettier` + `typescript`。

## 开发环境配置和运行指南（前端）

### 环境要求

- **Node.js 18+**（前端构建，Tauri 需要）
- **Rust 工具链**（仅构建桌面壳时需要；前端纯浏览器开发模式不需要）

### 常用命令

```bash
# 安装依赖
cd desktop && npm install

# 完整桌面开发（自动拉起后端）
npm run tauri:dev
# 或 Windows 一键：run_desktop_dev.bat

# 仅前端开发（需后端已在 12333 端口运行）
npm run dev          # dev server: 127.0.0.1:1420

# 前端测试 / 代码检查
npm run test           # vitest
npm run test:watch
npm run typecheck      # tsc --noEmit（npm run build 时自动先执行）
npm run lint / lint:fix
npm run format         # Prettier
```

### 测试（前端）

- 框架 `vitest` + `jsdom` + `@solidjs/testing-library`：`cd desktop && npm run test`（也可用仓库根 `python run_vitest.py` 绕过 PowerShell 编码问题）
- 测试文件在 `desktop/src/__tests__/`
