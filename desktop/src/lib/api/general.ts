/**
 * General API — version, translators, jobs, plugins, settings, templates.
 */
import { apiRequest } from "./client";
import { getPromptTemplateOverridesForJob } from "./preferences";
import type {
  AppSettings,
  CheckBatchSizeResult,
  FetchOpenAIModelsPayload,
  FetchOpenAIModelsResponse,
  InputStatsResult,
  Job,
  JobsResponse,
  McpToolInfo,
  ModelCheckResult,
  StageModelsCheckResult,
  PluginInfo,
  PluginsResponse,
  PipelineStagesResponse,
  PipelineStageInfo,
  ProblemTypeInfo,
  ProblemTypesResponse,
  PromptTemplatesResponse,
  PromptTemplateInfo,
  SubmitJobPayload,
  TranslatorOption,
  TranslatorsResponse,
  VersionCheckResponse,
  VersionResponse,
} from "./types";

// ---- Version ----

export async function fetchVersion() {
  const response = await apiRequest<VersionResponse>("/api/version");
  return response;
}

export async function fetchVersionCheck() {
  return apiRequest<VersionCheckResponse>("/api/version/check");
}

// ---- Translators ----

export async function fetchTranslators() {
  const response = await apiRequest<TranslatorsResponse>("/api/translators");
  return response.translators;
}

// ---- Pipeline stages ----

/** 获取流水线阶段清单（后端为唯一真源，前端据此渲染阶段开关） */
export async function fetchPipelineStages() {
  return apiRequest<PipelineStagesResponse>("/api/pipeline-stages");
}

// ---- Jobs ----

export async function fetchJobs() {
  const response = await apiRequest<JobsResponse>("/api/jobs");
  return response.jobs;
}

export async function fetchJob(jobId: string) {
  return apiRequest<Job>(`/api/jobs/${jobId}`);
}

export async function submitJob(payload: SubmitJobPayload) {
  const overrides = getPromptTemplateOverridesForJob(payload.translator);
  const payloadWithOverrides =
    Object.keys(overrides).length > 0
      ? { ...payload, prompt_template_overrides: overrides }
      : payload;
  return apiRequest<Job>("/api/jobs", {
    body: JSON.stringify(payloadWithOverrides),
    headers: { "Content-Type": "application/json" },
    method: "POST",
  });
}

// ---- Plugins ----

export async function fetchPlugins() {
  const response = await apiRequest<PluginsResponse>("/api/plugins");
  return response.plugins;
}

// ---- Problem types ----

export async function fetchProblemTypes() {
  const response = await apiRequest<ProblemTypesResponse>("/api/problem-types");
  return response.problem_types;
}

/** 问题类型目录 + problemAnalyze 阈值默认值（同一请求取回；默认值用于表单回退，避免前端硬编码）。 */
export async function fetchProblemTypeCatalog() {
  const response = await apiRequest<ProblemTypesResponse>("/api/problem-types");
  return {
    types: response.problem_types,
    defaults: response.problem_analyze_defaults ?? {},
  };
}

// ---- Translation guidelines ----

export async function fetchTranslationGuidelines() {
  const response = await apiRequest<{ guidelines: string[] }>("/api/translation-guidelines");
  return response.guidelines;
}

// ---- User guides ----

/** 使用指南篇目列表（guides/ 目录下的 .md 文件名，已排序） */
export async function fetchGuides() {
  const response = await apiRequest<{ guides: string[] }>("/api/guides");
  return response.guides;
}

/** 读取单篇使用指南内容；文件名未在白名单内时后端返回 404 */
export async function fetchGuideContent(name: string) {
  return apiRequest<{ name: string; content: string }>(`/api/guides/${encodeURIComponent(name)}`);
}

// ---- App settings ----

export async function fetchAppSettings() {
  return apiRequest<AppSettings>("/api/app-settings");
}

export async function updateAppSettings(settings: AppSettings) {
  return apiRequest<AppSettings>("/api/app-settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
}

// ---- MCP tools ----

/** 获取 MCP 工具清单（名称/描述/读写类别，后端为唯一真源），供设置页渲染工具开关 */
export async function fetchMcpTools() {
  const response = await apiRequest<{ tools: McpToolInfo[] }>("/api/mcp-tools");
  return response.tools;
}

// ---- Prompt templates ----

export async function fetchPromptTemplates() {
  return apiRequest<PromptTemplatesResponse>("/api/prompt-templates");
}

// ---- OpenAI-Compatible model list ----

export async function fetchOpenAIModels(payload: FetchOpenAIModelsPayload) {
  return apiRequest<FetchOpenAIModelsResponse>("/api/openai-models", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

// ---- Model availability check ----

export async function checkModelAvailability(payload: {
  projectId: string;
  translator: string;
  configFileName?: string;
  backendProfile?: string;
  backendProfileData?: Record<string, unknown>;
}): Promise<ModelCheckResult> {
  return apiRequest<ModelCheckResult>(`/api/projects/${payload.projectId}/check-model`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    // 探活要逐个 token 真实请求模型，慢模型下单次可达数十秒（实测 39s）；
    // 后端已把检测路径封顶 30s/token 组并降为 1 次重试，前端留足余量避免假超时
    timeoutMs: 90000,
    body: JSON.stringify({
      translator: payload.translator,
      config_file_name: payload.configFileName ?? "config.yaml",
      backend_profile: payload.backendProfile ?? "",
      backend_profile_data: payload.backendProfileData ?? null,
    }),
  });
}

// ---- Stage backends availability check（大阶段独立 API 独立检测，设置页入口） ----

export async function checkStageModelsAvailability(payload: {
  projectId: string;
  configFileName?: string;
}): Promise<StageModelsCheckResult> {
  return apiRequest<StageModelsCheckResult>(
    `/api/projects/${payload.projectId}/check-stage-models`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // 与 check-model 同口径：探活逐 token 真实请求模型，前端留足余量避免假超时
      timeoutMs: 90000,
      body: JSON.stringify({
        config_file_name: payload.configFileName ?? "config.yaml",
      }),
    },
  );
}

// ---- Batch-size precheck (批次划分预检) ----

export async function checkBatchSize(payload: {
  projectId: string;
  translator: string;
  configFileName?: string;
}): Promise<CheckBatchSizeResult> {
  return apiRequest<CheckBatchSizeResult>(
    `/api/projects/${payload.projectId}/check-batch-size`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        translator: payload.translator,
        config_file_name: payload.configFileName ?? "config.yaml",
      }),
    },
  );
}

// ---- Input stats precheck (输入目录体积统计，用于 git 管理建议) ----

export async function fetchInputStats(projectId: string): Promise<InputStatsResult> {
  return apiRequest<InputStatsResult>(`/api/projects/${projectId}/input-stats`);
}

// Re-export types for convenience
export type {
  AppSettings,
  CheckBatchSizeResult,
  FetchOpenAIModelsPayload,
  FetchOpenAIModelsResponse,
  InputStatsResult,
  Job,
  ModelCheckResult,
  StageModelsCheckResult,
  PluginInfo,
  ProblemTypeInfo,
  PromptTemplateInfo,
  PipelineStageInfo,
  SubmitJobPayload,
  TranslatorOption,
  VersionCheckResponse,
};
