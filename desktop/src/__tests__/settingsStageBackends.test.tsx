/**
 * 设置页「大阶段独立 API 接入」卡片（stageBackends 卡片自项目设置页迁移至此）。
 *
 * 覆盖：
 *   1. 卡片渲染：阶段字段由 /api/pipeline-stages 派生（后端不可达时退回旧 4 键）；
 *      无打开项目时下拉禁用并提示
 *   2. 保存：变更 select 后按「读最新配置 → 合并 → 写回」提交到 PUT /config，
 *      common.stageBackends 合并卡外未知键（读-改-写语义，变更即保存）
 *   3. 检测：POST /check-stage-models，结果逐行就地展示（成功/失败/跳过重复）；
 *      请求失败显示错误
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, cleanup, fireEvent, waitFor } from "@solidjs/testing-library";
import { SettingsPage } from "../pages/settings/SettingsPage";
import { setAppState } from "../stores/appStore";
import {
  fetchVersion,
  fetchVersionCheck,
  fetchAppSettings,
  updateAppSettings,
  fetchPipelineStages,
  checkStageModelsAvailability,
} from "../lib/api/general";
import { fetchProjectConfig, updateProjectConfig } from "../lib/api/project";
import type {
  AppSettings,
  ModelCheckStageResult,
  PipelineStageInfo,
} from "../lib/api/types";

vi.mock("../lib/api/general", () => ({
  fetchVersion: vi.fn(),
  fetchVersionCheck: vi.fn(),
  fetchAppSettings: vi.fn(),
  updateAppSettings: vi.fn(),
  fetchPipelineStages: vi.fn(),
  checkStageModelsAvailability: vi.fn(),
}));

vi.mock("../lib/api/project", () => ({
  fetchProjectConfig: vi.fn(),
  updateProjectConfig: vi.fn(),
}));

const mockedFetchVersion = vi.mocked(fetchVersion);
const mockedFetchVersionCheck = vi.mocked(fetchVersionCheck);
const mockedFetchAppSettings = vi.mocked(fetchAppSettings);
const mockedUpdateAppSettings = vi.mocked(updateAppSettings);
const mockedFetchPipelineStages = vi.mocked(fetchPipelineStages);
const mockedCheckStage = vi.mocked(checkStageModelsAvailability);
const mockedFetchProjectConfig = vi.mocked(fetchProjectConfig);
const mockedUpdateProjectConfig = vi.mocked(updateProjectConfig);

const PID = "projA";

/** 全局 API 配置名清单（下拉选项源，经 preferences 的 localStorage 存储） */
function seedProfiles(names: string[]) {
  const map: Record<string, unknown> = {};
    for (const n of names) map[n] = { "OpenAI-Compatible": { tokens: [] } };
  localStorage.setItem("galtransl-backend-profiles", JSON.stringify(map));
}

// 与后端 pipeline_stages 对齐的最小阶段清单（含 backend_slot）
const STAGES: PipelineStageInfo[] = [
  mkStage("global_analysis", "全局游戏分析", 3, "global_analysis"),
  mkStage("translate", "翻译执行", 5, "translate"),
];
function mkStage(
  key: string,
  label: string,
  order: number,
  backend_slot: string,
): PipelineStageInfo {
  return {
    key,
    label,
    order,
    display_label: `阶段 ${order}：${label}`,
    index: order - 1,
    enabled_key: `internals.pipeline.enable${key}`,
    backend_slot,
    depends_on: [],
    backend_names: [],
    sample_key: "",
    needs_compressed_text: false,
  };
}

function appSettings(): AppSettings {
  return { printTranslationLogInTerminal: true, mcpDisabledTools: [] };
}

/** 设置页项目配置夹具：stageBackends 含一个卡外未知键（合并写回时必须保留） */
function projectConfig() {
  return {
    config: {
      common: {
        saveLog: true,
        stageBackends: { translate: "主力配置", future_slot: "旧配置" },
      },
    },
  };
}

function stageRow(container: HTMLElement, key: string) {
  const select = container.querySelector<HTMLSelectElement>(
    `select[data-stage-key="${key}"]`,
  );
  expect(select, `找不到阶段下拉 ${key}`).toBeTruthy();
  return select!;
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  setAppState({
    activeProjectId: PID,
    activeConfigFileName: "config.yaml",
    configNameDetecting: false,
    activeFilePath: null,
    dirtyFiles: [],
  });
  mockedFetchVersion.mockResolvedValue({ version: "0.0.0" } as never);
  mockedFetchVersionCheck.mockResolvedValue({
    version: "0.0.0",
    update_available: false,
  } as never);
  mockedFetchAppSettings.mockResolvedValue(appSettings());
  mockedUpdateAppSettings.mockImplementation((s) => Promise.resolve(s));
  mockedFetchPipelineStages.mockResolvedValue({ stages: STAGES } as never);
  mockedCheckStage.mockResolvedValue({ ok: true, stages: [] } as never);
  mockedFetchProjectConfig.mockResolvedValue(projectConfig() as never);
  mockedUpdateProjectConfig.mockResolvedValue({ success: true } as never);
});

afterEach(() => {
  cleanup();
  setAppState("activeProjectId", null);
  setAppState("activeConfigFileName", null);
});

describe("设置页 大阶段独立 API 卡片（迁移自项目设置页）", () => {
  it("按 /api/pipeline-stages 渲染阶段下拉；已配置值回显；卡外未知键保留在写回合并中", async () => {
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    expect(stageRow(container, "global_analysis").value).toBe("");
    // select 的动态插入项保证已配置但不在列表中的值可见（"主力配置" 未在 profile 清单中）
    const opts = [...stageRow(container, "translate").options].map((o) => o.value);
    expect(opts).toContain("主力配置");
    expect(opts[0]).toBe("");
  });

  it("变更 select：乐观更新并串行读-改-写，写回合并卡外未知键", async () => {
    seedProfiles(["主力配置", "备用配置"]);
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    fireEvent.change(stageRow(container, "global_analysis"), {
      target: { value: "备用配置" },
    });
    await waitFor(() => {
      expect(mockedUpdateProjectConfig).toHaveBeenCalled();
    });
    const payload = mockedUpdateProjectConfig.mock.calls[0][1] as unknown as {
      config: { common: Record<string, unknown> };
      config_file_name: string;
    };
    expect(payload.config_file_name).toBe("config.yaml");
    const stageBackends = payload.config.common.stageBackends as Record<string, string>;
    // 新值写入；同卡已展示键保留；卡外未知键（后端新增槽位）不被整体覆盖丢掉
    expect(stageBackends.global_analysis).toBe("备用配置");
    expect(stageBackends.translate).toBe("主力配置");
    expect(stageBackends.future_slot).toBe("旧配置");
    // 其它 common 字段不受影响
    expect(payload.config.common.saveLog).toBe(true);
    // 本地立即回显（乐观更新）
    expect(stageRow(container, "global_analysis").value).toBe("备用配置");
  });

  it("选择「跟随任务主配置」时写回空串", async () => {
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    fireEvent.change(stageRow(container, "translate"), { target: { value: "" } });
    await waitFor(() => {
      expect(mockedUpdateProjectConfig).toHaveBeenCalled();
    });
    const payload = mockedUpdateProjectConfig.mock.calls[0][1] as unknown as {
      config: { common: Record<string, unknown> };
    };
    const stageBackends = payload.config.common.stageBackends as Record<string, string>;
    expect(stageBackends.translate).toBe("");
    expect(stageRow(container, "translate").value).toBe("");
  });

  it("保存失败：就地显示错误", async () => {
    seedProfiles(["主力配置", "X"]);
    mockedUpdateProjectConfig.mockRejectedValueOnce(new Error("后端不可达"));
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    fireEvent.change(stageRow(container, "translate"), { target: { value: "X" } });
    await waitFor(() => {
      expect(mockedUpdateProjectConfig).toHaveBeenCalled();
    });
    await waitFor(() => {
      const err = [...container.querySelectorAll(".settings-error")].some((el) =>
        el.textContent?.includes("保存大阶段独立 API 失败"),
      );
      expect(err).toBe(true);
    });
  });

  it("无打开项目：下拉禁用、检测按钮禁用并提示", async () => {
    setAppState("activeProjectId", null);
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(container.querySelector("#settings-stage-backends")).not.toBeNull();
    });
    expect(stageRow(container, "translate").disabled).toBe(true);
    const checkBtn = [...container.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("检测全部阶段"),
    ) as HTMLButtonElement;
    expect(checkBtn.disabled).toBe(true);
    expect(container.textContent).toContain("请先打开一个项目");
  });
});

describe("设置页 大阶段独立 API 可用性检测", () => {
  it("检测全部阶段：请求带项目与配置名，结果逐行就地展示（成功/失败/跳过）", async () => {
    const results: ModelCheckStageResult[] = [
      {
        stage: "global_analysis",
        profile: "元数据配置",
        ok: true,
        available: 2,
        total: 2,
        message: "模型可用，可用 token 2/2",
      },
      {
        stage: "translate",
        profile: "主力配置",
        ok: false,
        available: 0,
        total: 1,
        message: "所有 1 个 token 均不可用（endpoint 无响应或 key 无效）",
      },
      {
        stage: "proofread",
        profile: "主力配置",
        ok: true,
        available: -1,
        total: -1,
        message: "与已检测的 API 配置相同，跳过重复检测",
      },
    ];
    mockedCheckStage.mockResolvedValue({ ok: false, stages: results } as never);
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    const checkBtn = [...container.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("检测全部阶段"),
    ) as HTMLButtonElement;
    expect(checkBtn.disabled).toBe(false);
    fireEvent.click(checkBtn);
    await waitFor(() => {
      expect(mockedCheckStage).toHaveBeenCalledWith({
        projectId: PID,
        configFileName: "config.yaml",
      });
    });
    await waitFor(() => {
      const ga = container.querySelector('[data-stage-result="global_analysis"]');
      expect(ga?.classList.contains("settings-check-ok")).toBe(true);
      expect(ga?.textContent).toContain("2/2");
      const tr = container.querySelector('[data-stage-result="translate"]');
      expect(tr?.classList.contains("settings-error")).toBe(true);
      expect(tr?.textContent).toContain("均不可用");
      const pr = container.querySelector('[data-stage-result="proofread"]');
      expect(pr?.classList.contains("settings-hint")).toBe(true);
      expect(pr?.textContent).toContain("跳过重复检测");
    });
  });

  it("未配置任何阶段独立 API：显示未配置提示（hint 而非错误）", async () => {
    mockedCheckStage.mockResolvedValue({
      ok: true,
      stages: [],
      message: "未配置任何阶段独立 API（common.stageBackends），无需检测",
    } as never);
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    const checkBtn = [...container.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("检测全部阶段"),
    ) as HTMLButtonElement;
    fireEvent.click(checkBtn);
    await waitFor(() => {
      const hint = [...container.querySelectorAll(".settings-hint")].some((el) =>
        el.textContent?.includes("未配置任何阶段独立 API"),
      );
      expect(hint).toBe(true);
    });
  });

  it("检测请求失败：显示错误且按钮恢复可用", async () => {
    mockedCheckStage.mockRejectedValue(new Error("检测请求失败"));
    const { container } = render(() => <SettingsPage />);
    await waitFor(() => {
      expect(stageRow(container, "translate").value).toBe("主力配置");
    });
    const checkBtn = [...container.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("检测全部阶段"),
    ) as HTMLButtonElement;
    fireEvent.click(checkBtn);
    await waitFor(() => {
      const err = [...container.querySelectorAll(".settings-error")].some((el) =>
        el.textContent?.includes("检测请求失败"),
      );
      expect(err).toBe(true);
      expect((checkBtn as HTMLButtonElement).disabled).toBe(false);
    });
  });
});
