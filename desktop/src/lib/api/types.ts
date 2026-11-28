/**
 * API Type Definitions
 *
 * All shared TypeScript types for API requests and responses.
 */

export type ConnectionPhase = "connecting" | "online" | "offline";

export type JobStatus = "pending" | "running" | "completed" | "failed" | "cancelled";

export type TranslatorOption = {
  description: string;
  name: string;
  /** 中文短名（后端单源）；旧后端/缓存载荷缺失或空白时回退引擎名 */
  label?: string;
  /** 分组标识（translate/analysis/postprocess/other）；缺失或未知值归「其它」组 */
  group?: string;
  /** 组内顺序号；缺失时排在所属组末尾（保持后端下发顺序） */
  order?: number;
};

/** 模型可用性检测结果（POST /api/projects/:id/check-model 返回） */
export type ModelCheckResult = {
  /** 是否通过：applicable 时表示有可用 token；非 applicable 时恒为 true */
  ok: boolean;
  /** 该后端是否适用 token 检测（OpenAI-Compatible 类为 true，本地/特殊端点为 false） */
  applicable: boolean;
  /** 检测后可用 token 数 */
  available: number;
  /** 配置中 token 总数 */
  total: number;
  /** 后端名称（translator） */
  engine: string;
  /** 给用户看的状态说明 */
  message: string;
  /** 大阶段独立 API（stageBackends）分阶段检测结果；未配置阶段独立 API 时缺省 */
  stages?: ModelCheckStageResult[];
};

/** 大阶段独立 API 的单阶段检测结果 */
export type ModelCheckStageResult = {
  stage: string;
  profile: string;
  ok: boolean;
  /** 本地/特殊端点无需检测时为 false（阶段检测恒为 true，保留字段对齐主结果） */
  applicable?: boolean;
  /** -1 表示与本次检测中已探活的配置相同，跳过重复探测 */
  available: number;
  total: number;
  message: string;
};

/** POST /api/projects/:id/check-stage-models 返回（设置页 stageBackends 独立检测） */
export type StageModelsCheckResult = {
  /** 全部已检测阶段均可用；未配置任何阶段时恒为 true */
  ok: boolean;
  stages: ModelCheckStageResult[];
  /** stages 为空时的提示（未配置）；检测失败的整体原因 */
  message?: string;
};

/** 批次划分预检结果（POST /api/projects/:id/check-batch-size 返回） */
export type CheckBatchSizeResult = {
  /** 最大可自然划分文件行数（0.9 * max_batch_size * max_batches） */
  max_natural_lines: number;
  /** 行数超限的待翻译文件列表 */
  oversize_files: Array<{ filename: string; lines: number }>;
  /** 是否适用本次预检（仅 ForGal-full-pipeline / ForBatchMetaData 为 true） */
  applicable: boolean;
};

/** 输入目录体积统计（GET /api/projects/:id/input-stats 返回） */
export type InputStatsResult = {
  /** 实际统计的输入目录路径 */
  input_dir: string;
  /** 输入目录文件字节总大小 */
  total_bytes: number;
  /** 输入目录文件数 */
  file_count: number;
  /** 建议阈值（字节） */
  threshold_bytes: number;
  /** 超过阈值时为 true，建议用户用 git 管理翻译项目 */
  suggest_git: boolean;
};

export type Job = {
  config_file_name: string;
  created_at: string;
  error: string;
  finished_at: string;
  job_id: string;
  project_dir: string;
  started_at: string;
  status: JobStatus;
  success: boolean;
  translator: string;
  gendic_added_entries?: number;
  gendic_duplicated_entries?: number;
  /** 任务文件子集（路线图工作台等入口下发；空=全项目） */
  file_filter?: string[];
  /** 按任务覆盖的配置键列表（仅键名摘要） */
  config_overrides?: string[];
};

export type PromptTemplateOverride = {
  system_prompt?: string;
  user_prompt?: string;
};

export type SubmitJobPayload = {
  config_file_name: string;
  project_dir: string;
  translator: string;
  backend_profile?: string;
  backend_profile_data?: Record<string, unknown>;
  prompt_template_overrides?: Record<string, PromptTemplateOverride>;
  /** 文件子集（路线图工作台按所选文件下发；缺省=全项目） */
  file_filter?: string[];
  /** 按任务覆盖配置（点分键 -> 标量/列表，如 internals.promptBlocks.*） */
  config_overrides?: Record<string, unknown>;
};

// ---- 路线图工作台 ----

export type MetadataSearchMatch = {
  file: string;
  type: "filemeta" | "batchmeta";
  field: string;
  snippet: string;
};

export type MetadataSearchResponse = {
  scope: string;
  query: string;
  total_files: number;
  matched_files: string[];
  matches: MetadataSearchMatch[];
  truncated: boolean;
};

export type TranslatorsResponse = {
  translators: TranslatorOption[];
};

export type JobsResponse = {
  jobs: Job[];
};

export type ErrorResponse = {
  error?: string;
};

export type ProjectConfigTemplateResponse = {
  content: string;
};

// ---- Project API types ----

export type ProjectConfigResponse = {
  config: Record<string, unknown>;
  project_dir: string;
  config_file_name: string;
};

export type ConfigSchemaResponse = {
  project_dir: string;
  parameters: Record<string, string>;
};

export type ProjectConfigUpdatePayload = {
  config: Record<string, unknown>;
  config_file_name: string;
  /** 兼容字段：后端 PUT /config 不消费（仅 /api/projects/init 消费同名可选字段） */
  pipeline?: Record<string, boolean>;
  /** 向导保存时携带的「生成示例文件」阶段键集合（独立于禁用阶段） */
  sample_stages?: string[];
};

export type FileEntry = {
  name: string;
  is_file: boolean;
  size: number;
  modified: string;
  entry_count?: number;
  /** 是否为元数据文件（FileMetaData.json / BatchMetadata.json），与平铺译文缓存不在同目录 */
  is_metadata?: boolean;
};

/** 缓存目录树节点（递归）。path 为相对缓存根目录的路径，使用 '/' 分隔。 */
export type FileNode = {
  name: string;
  path: string;
  is_file: boolean;
  size: number;
  modified: string;
  is_metadata?: boolean;
  entry_count?: number;
  children?: FileNode[];
};

export type ProjectFilesResponse = {
  project_dir: string;
  input_dir: string;
  output_dir: string;
  cache_dir: string;
  input_files: FileEntry[];
  output_files: FileEntry[];
  cache_files: FileNode[];
};

export type CacheFileResponse = {
  project_dir: string;
  filename: string;
  entries: CacheEntry[];
};

/* H 剧情区间（来自 pass2 批次元数据，换算为缓存条目 index 口径） */
/* h 为 0-1 浮点 H 强度（可选，兼容旧接口；>=0.5 视为 H 区间） */
export type CacheHRange = { lo: number; hi: number; h?: number };
export type CacheHrangesResponse = {
  batch_exists: boolean;
  has_h: boolean;
  h_ranges: CacheHRange[];
};

/* 元数据 — per-file 模式（filemeta/batchmeta/globalprompt/plotroute/routeanalysis），每文件独立 JSON */
export type MetadataEntry = Record<string, unknown>;
export type MetadataType = "filemeta" | "batchmeta" | "globalprompt" | "plotroute" | "routeanalysis";
export type PerFileMetadataResponse = {
  exists: boolean;
  type: MetadataType;
  filename?: string;
  entry: MetadataEntry | null;
  path?: string;
};

export type CacheEntry = {
  index: number;
  name: string | string[];
  pre_src: string;
  post_src: string;
  pre_dst: string;
  proofread_dst?: string;
  trans_by?: string;
  proofread_by?: string;
  problem?: string;
  skip_check?: boolean;
  trans_conf?: number;
  doub_content?: string;
  unknown_proper_noun?: string;
  pre_jp?: string;
  post_jp?: string;
  pre_zh?: string;
  proofread_zh?: string;
  post_zh_preview?: string;
  post_dst_preview?: string;
  alt_dst?: string;
  suspected_error?: string; // AI 语义检测标记（ForSemCheck 产出，ForSemCheckAgain 复核确认/撤销，非空即"疑似错误"，随缓存透传）
  tone_issue?: string; // AI 词语色彩检查标记（ForToneCheck 产出，ForToneCheckAgain 复核确认/撤销，非空即"词语色彩不一致"，随缓存透传）
  verbose_issue?: string; // AI 节奏冗长检测标记（ForVerboseCheck 产出，ForVerboseCheckAgain 复核确认/撤销，非空即"节奏冗长"，随缓存透传）
  fluency_issue?: string; // AI 中文通顺检测标记（ForFluencyCheck 产出，ForFluencyCheckAgain 复核确认/撤销，非空即"中文不顺"，随缓存透传）
  ngram_issue?: string; // n-gram 语域检测标记：0.7.0 起入口下线，字段保留兼容旧缓存（不再产生新标记）
};

export type CacheSearchField = "all" | "src" | "dst" | "problem";

export type CacheSearchResult = {
  filename: string;
  index: number;
  speaker: string | string[];
  post_src: string;
  pre_dst: string;
  match_src: boolean;
  match_dst: boolean;
  match_speaker: boolean;
  match_problem: boolean;
  problem: string;
  trans_by: string;
};

export type CacheSearchResponse = {
  results: CacheSearchResult[];
  total: number;
};

/** 替换字段：原文（src）/问题（problem）不可替换，搜索请用 CacheSearchField */
export type CacheReplaceField = "dst" | "all";

export type CacheReplaceEntryRequest = {
  query: string;
  replacement: string;
  field: CacheReplaceField;
  filename: string;
  index: number;
  dry_run?: boolean;
};

export type CacheReplaceFileDetail = {
  filename: string;
  matches: number;
  entries?: CacheEntry[];
};

export type CacheReplaceResponse = {
  success: boolean;
  total_matches: number;
  total_files: number;
  dry_run: boolean;
  file_details: CacheReplaceFileDetail[];
};

/** 文件进度阶段 key：文件级元数据 / 批次级元数据 / 翻译执行 / 校对（预留，暂无独立缓存文件） */
export type FileStageKey = "meta" | "batch" | "trans" | "proofread";

/** 单个文件的阶段完成状态 */
export type FileStage = {
  key: FileStageKey;
  done: boolean;
};

export type FileProgress = {
  filename: string;
  total: number;
  translated: number;
  problems: number;
  failed: number;
  /** 阶段完成状态（文件名右侧绿矩形 + 最新阶段进度条的数据源） */
  stages?: FileStage[];
};

export type ProjectProgressResponse = {
  project_dir: string;
  total: number;
  translated: number;
  problems: number;
  failed: number;
  files: FileProgress[];
};

export type RuntimeJob = {
  job_id: string;
  status: JobStatus;
  translator: string;
  created_at: string;
  started_at: string;
  finished_at: string;
  error?: string;
  gendic_added_entries?: number;
  gendic_duplicated_entries?: number;
  /** 任务文件子集（路线图工作台等入口下发；空=全项目） */
  file_filter?: string[];
  /** 按任务覆盖的配置键列表（仅键名摘要） */
  config_overrides?: string[];
};

export type ProjectRuntimeSummary = {
  total: number;
  translated: number;
  problems: number;
  failed: number;
  percent: number;
  workers_active: number;
  workers_configured: number;
  translation_speed_lpm: number;
  eta_seconds: number | null;
  updated_at: string;
};

export type ProjectRuntimeErrorEntry = {
  id: string;
  ts: string;
  kind: string;
  level: string;
  message: string;
  filename: string;
  index_range: string;
  retry_count: number | null;
  model: string;
  sleep_seconds: number | null;
};

export type ProjectRuntimeSuccessEntry = {
  id: string;
  ts: string;
  filename: string;
  index: number;
  speaker: string | string[] | null;
  source_preview: string;
  translation_preview: string;
  trans_by: string;
};

export type ProjectRetranslStatEntry = {
  key: string;
  count: number;
};

export type WorkerPromptPreview = {
  worker_id: string;
  preview: string;
  filename: string;
  batch: string;
  updated_at: string;
};

/** 流式首字状态灯取值，与后端 TTFTStatus 常量对应 */
export type TTFTStatus =
  | "IDLE"
  | "WAITING"
  | "FIRST_TOKEN"
  | "RETRYING"
  | "CANCELLED"
  | "COMPLETED";

/** 单个 worker 当前请求的流式首字状态与首字响应时间 */
export type TTFTPreview = {
  worker_id: string;
  status: TTFTStatus;
  ttft_ms: number | null;
  model: string;
  updated_at: string;
};

export type ProjectRuntimeResponse = {
  project_dir: string;
  job: RuntimeJob | null;
  summary: ProjectRuntimeSummary;
  stage: string;
  stage_index: number;
  stage_total: number;
  current_file: string;
  /** 当前文件被切分的 chunk/批次序号（翻译阶段有效，第 N 批） */
  current_batch: number;
  /** 当前文件的总批次数 */
  batch_total: number;
  latest_prompt_preview: string;
  /** 按 worker_id 隔离的最新结果预览快照（key 为 worker 标识，覆盖式；非 worker 上下文的后端统一写入公共 key "-1"） */
  translation_previews: Record<string, string>;
  /** 多 worker 并发时按 worker_id 隔离的提示词快照（key 为 worker 标识） */
  prompt_previews: Record<string, WorkerPromptPreview>;
  /** 多 worker 并发时按 worker_id 隔离的流式首字状态灯（key 为 worker 标识） */
  ttft_states: Record<string, TTFTPreview>;
  recent_errors: ProjectRuntimeErrorEntry[];
  recent_successes: ProjectRuntimeSuccessEntry[];
  /** 一次性用户提示（后端流水线阶段告知），前端 toast 后调用 clearRuntimeNotices 清除 */
  notices: string[];
  retransl_stats: ProjectRetranslStatEntry[];
  files: FileProgress[];
};

export type StopProjectResponse = {
  success: boolean;
  project_dir: string;
  job_id: string;
  status: JobStatus;
  message: string;
};

export type BuildOutputResponse = {
  success: boolean;
  project_dir: string;
  built_files: string[];
  total_built: number;
  errors?: string[];
};

/** 构建前校验：单条内容异常 */
export type BuildValidationIssue = {
  file: string;
  issue: string;
};

/** POST /api/projects/:id/build/validate 响应（仅提示，不阻断构建） */
export type BuildValidationResponse = {
  ok: boolean;
  input_total: number;
  cache_total: number;
  missing_files: string[];
  content_issues: BuildValidationIssue[];
};

export type DictFileContent = {
  path: string;
  lines: string[];
  count: number;
  mtime?: number | null;
  error?: string;
};

export type ProjectDictionaryResponse = {
  project_dir: string;
  default_dict_folder: string;
  pre_dict_files: string[];
  gpt_dict_files: string[];
  gpt_dict_files_h: string[];
  gpt_dict_files_nh: string[];
  post_dict_files: string[];
  h_dict_files: string[];
  dict_contents: Record<string, DictFileContent>;
};

export type DictionaryCategory = "pre" | "gpt" | "gpth" | "gptnh" | "post" | "h" | "forbiddenh" | "forbiddennh" | "forbidden";

export type ProjectDictionaryManagerResponse = {
  project_dir: string;
  config_file_name: string;
  pre_dict_files: string[];
  gpt_dict_files: string[];
  gpt_dict_files_h: string[];
  gpt_dict_files_nh: string[];
  post_dict_files: string[];
  h_dict_files: string[];
  forbidden_dict_files_h: string[];
  forbidden_dict_files_nh: string[];
  dict_contents: Record<string, DictFileContent>;
};

export type CommonDictionaryManagerResponse = {
  dict_dir: string;
  pre_dict_files: string[];
  gpt_dict_files: string[];
  gpt_dict_files_h: string[];
  gpt_dict_files_nh: string[];
  post_dict_files: string[];
  h_dict_files: string[];
  forbidden_dict_files_h: string[];
  forbidden_dict_files_nh: string[];
  dict_contents: Record<string, DictFileContent>;
};

export type ProblemEntry = {
  filename: string;
  index: number;
  speaker: string | string[];
  post_src: string;
  pre_dst: string;
  problem: string;
  trans_by: string;
  post_jp?: string;
  pre_zh?: string;
};

export type ProjectProblemsResponse = {
  project_dir: string;
  problems: ProblemEntry[];
  total: number;
};

export type AltTransEntry = {
  filename: string;
  index: number;
  speaker: string | string[];
  post_src: string;
  pre_dst: string;
  alt_dst: string;
  trans_by: string;
  post_jp?: string;
  pre_zh?: string;
};

export type ProjectAltTransResponse = {
  project_dir: string;
  alts: AltTransEntry[];
  total: number;
};

/** GET /api/projects/:id/fix-report 单条修复/改进采纳明细（后端 BaseSparseFixRound 采集） */
export type FixReportEntry = {
  /** 流水线内部文件名（展示用；子目录以 -} 连接，非缓存路径） */
  filename: string;
  /** 缓存相对路径（如 pass3_cache/xx.json），跳转校对页用；旧报告可能缺失 */
  cache_path?: string;
  index: number;
  speaker: string;
  post_src: string;
  /** 采纳前的当前译文（proofread_zh 或 pre_dst） */
  old_dst: string;
  /** 本轮采纳的新译文（主译文覆盖值或 alt_dst 备选值） */
  new_dst: string;
  /** 半角逗号分隔的问题类型名（改进轮可能为空串） */
  problems: string;
  /** 产生本次修复的后端引擎名（如 ForImproveTranslation） */
  backend: string;
  /** true=已覆盖主译文（swapFixToCurrent），false=写入备选译文 alt_dst */
  writes_main: boolean;
};

/** GET /api/projects/:id/fix-report 按文件分组的修复明细 */
export type FixReportFileGroup = {
  filename: string;
  count: number;
  /** 明细超过单文件上限被截断（count 仍精确） */
  truncated: boolean;
  entries: FixReportEntry[];
};

/** GET /api/projects/:id/fix-report 响应（本次任务修复/改进报告） */
export type FixReportResponse = {
  project_dir: string;
  exists: boolean;
  label: string;
  started_at: string;
  finished_at: string;
  total: number;
  truncated: boolean;
  files: FixReportFileGroup[];
};

/** POST /api/projects/:id/cache/check 单条目重检结果 */
export type CacheCheckResult = {
  index: number;
  problem: string;
  post_dst_preview: string | null;
  skip_check: boolean;
};

/** POST /api/projects/:id/cache/check 响应（只检测不落盘） */
export type CacheCheckResponse = {
  success: boolean;
  filename?: string;
  results: CacheCheckResult[];
};

/** POST /api/projects/:id/cache/recheck-all 响应（启动后台全缓存重检，立即返回） */
export type CacheRecheckAllResponse = {
  success: boolean;
  started?: boolean;
  error?: string;
};

/** GET /api/projects/:id/cache/recheck-all/status 响应（重检进度状态） */
export type CacheRecheckStatusResponse = {
  running: boolean;
  checked: number;
  total: number;
  finished: boolean;
  success: boolean;
  error: string;
  rechecked: number;
  /** false 表示后端无该项目记录（从未重检或后端重启后状态丢失） */
  has_state: boolean;
};

// ---- Name Table API types ----

export type NameEntry = {
  src_name: string;
  dst_name: string;
  count: number;
};

export type NameTableResponse = {
  project_dir: string;
  source_file: string | null;
  names: NameEntry[];
};

export type NameTableGenerateResponse = {
  success: boolean;
  job_id?: string;
};

export type NameTableSaveResponse = {
  success: boolean;
  source_file: string;
  total: number;
};

export type NameDictResponse = {
  project_dir: string;
  name_dict: Record<string, string>;
};

export type ProjectLogsResponse = {
  project_dir: string;
  exists: boolean;
  total_lines?: number;
  lines: string[];
};

export type PluginInfo = {
  name: string;
  display_name: string;
  version: string;
  author: string;
  description: string;
  type: string;
  module: string;
  settings: Record<string, unknown>;
};

export type AppSettings = {
  printTranslationLogInTerminal: boolean;
  maxConcurrentJobs?: number;
  writeApiCallLog?: boolean;
  writeFrontendLog?: boolean;
  /** H 门禁开关，作用于 4 个内容写入类写工具（路线图/元数据/项目字典/缓存条目译文字段）；默认开启，MCP 独立进程实时读同一份 app_settings.json */
  mcpHGateEnabled?: boolean;
  /** 被禁用的 MCP 工具名黑名单（未列入者默认启用） */
  mcpDisabledTools?: string[];
};

export type McpToolInfo = {
  name: string;
  description: string;
  kind: "read" | "write";
};

export type ThemeMode =
  | "light-flat"
  | "dark-flat"
  | "light-vivid"
  | "dark-vivid"
  | "system";

export type CustomBackgroundPreference = {
  imageDataUrl: string;
  imageName: string;
  opacity: number;
  surfaceOpacity: number;
};

export type PluginsResponse = {
  plugins: PluginInfo[];
};

export type ProblemTypeInfo = {
  name: string;
  description: string;
};

export type ProblemTypesResponse = {
  problem_types: ProblemTypeInfo[];
  /** problemAnalyze 各阈值默认值（后端单一真源），供表单在该项未配置时回退显示 */
  problem_analyze_defaults?: Record<string, number>;
};

export type PromptTemplateInfo = {
  name: string;
  description: string;
  default_system_prompt: string;
  system_prompt: string;
  system_overridden: boolean;
  default_user_prompt: string;
  user_prompt: string;
  user_overridden: boolean;
  overridden: boolean;
};

export type PromptTemplatesResponse = {
  templates: PromptTemplateInfo[];
};

export type VersionCheckResponse = {
  version: string;
  latest_version: string | null;
  update_available: boolean;
  author?: string;
};

/** GET /api/version 返回：版本号 + 作者（以后端 AUTHOR 为准） */
export type VersionResponse = {
  version: string;
  author?: string;
};

// ---- Pipeline stages API types ----

/** 流水线阶段（唯一真源为后端 Frontend/pipeline_stages.py） */
export type PipelineStageInfo = {
  /** 阶段标识（英文 snake_case），前端与日志的稳定引用名 */
  key: string;
  /** 阶段中文显示名（不含"阶段 N"前缀） */
  label: string;
  /** 执行顺序 */
  order: number;
  /** 带编号的显示名，如「阶段 5：全局游戏分析」 */
  display_label: string;
  /** 在清单中的位置（0-based），与 display_label 的编号一致 */
  index: number;
  /** config.yaml 中控制该阶段开关的完整参数路径 */
  enabled_key: string;
  /** 使用的 stageBackends 槽位；空字符串表示不使用后端 */
  backend_slot: string;
  /** 依赖的阶段 key；被依赖阶段未执行时本阶段自动跳过 */
  depends_on: string[];
  /** 该阶段会实例化的后端引擎类名 */
  backend_names: string[];
  /** 「生成示例文件」对应的缓存产物名；空表示不支持 */
  sample_key: string;
  /** 是否要求阶段 1 的压缩文本非空 */
  needs_compressed_text: boolean;
};

/** GET /api/pipeline-stages 返回 */
export type PipelineStagesResponse = {
  stages: PipelineStageInfo[];
  /** 支持「生成示例文件」的阶段：缓存产物名 -> 阶段 key */
  sample_products: Record<string, string>;
  /** 默认流水线步骤顺序（internals.pipeline.steps 未配置时的等价清单，阶段 key 有序） */
  default_steps?: string[];
};

// ---- Backend Profiles API types ----

export type BackendProfilesResponse = {
  profiles: Record<string, Record<string, unknown>>;
};

export type BackendProfileResponse = {
  name: string;
  profile: Record<string, unknown>;
};

export type BackendProfilesMap = Record<string, Record<string, unknown>>;

// ---- OpenAI-Compatible model list types ----

export interface FetchOpenAIModelsPayload {
  endpoint: string;
  token: string;
  proxy?: { http?: string; https?: string } | string | null;
  timeout?: number;
}

export interface FetchOpenAIModelsResponse {
  models: string[];
  url: string;
}
