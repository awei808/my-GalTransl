import { createSignal, createEffect, onMount, onCleanup, For, Show } from "solid-js";
import { appState, setAppState, navigateTo, getActiveConfigFileName } from "../../stores/appStore";
import {
  getThemeModePreference,
  setThemeModePreference,
  getHideBackendConsolePreference,
  setHideBackendConsolePreference,
  getShowShortcutButtonsPreference,
  setShowShortcutButtonsPreference,
  getCustomBackgroundPreference,
  setCustomBackgroundPreference,
  clearCustomBackgroundPreference,
  getCacheBrowserFontSizePreference,
  setCacheBrowserFontSizePreference,
  getCachePageSizePreference,
  setCachePageSizePreference,
  getHomeHistoryRetentionLimit,
  setHomeHistoryRetentionLimit,
  getHomeJobRetentionLimit,
  setHomeJobRetentionLimit,
  CUSTOM_BACKGROUND_OPACITY_MIN,
  CUSTOM_BACKGROUND_OPACITY_MAX,
  CUSTOM_BACKGROUND_SURFACE_OPACITY_MIN,
  CUSTOM_BACKGROUND_SURFACE_OPACITY_MAX,
  HOME_LIST_LIMIT_MIN,
  HOME_LIST_LIMIT_MAX,
  CACHE_BROWSER_FONT_SIZE_MIN,
  CACHE_BROWSER_FONT_SIZE_MAX,
  CACHE_PAGE_SIZE_MIN,
  CACHE_PAGE_SIZE_MAX,
  fetchBackendProfiles,
  BACKEND_PROFILES_CHANGE_EVENT,
} from "../../lib/api/preferences";
import {
  fetchVersion,
  fetchVersionCheck,
  fetchAppSettings,
  updateAppSettings,
  fetchPipelineStages,
  checkStageModelsAvailability,
} from "../../lib/api/general";
import { APP_SETTINGS_TAXONOMY } from "../../lib/settings-taxonomy";
import { buildStageBackendFields } from "../../lib/stageBackendFields";
import { fetchProjectConfig, updateProjectConfig } from "../../lib/api/project";
import type { ModelCheckStageResult, PipelineStageInfo, ThemeMode } from "../../lib/api/types";
import { applyThemePreference } from "../../lib/theme";
import { compressImageToDataUrl } from "./imageCompress";
import { getErrorMessage } from "../../lib/errors";

const PROJECT_HOMEPAGE = "https://github.com/awei808/my-GalTransL";

export function SettingsPage() {
  // ── 外观 ──
  const [themeMode, setTheme] = createSignal<ThemeMode>(getThemeModePreference());
  const [hideConsole, setHideConsole] = createSignal(getHideBackendConsolePreference());
  const [showShortcutButtons, setShowShortcutButtons] = createSignal(getShowShortcutButtonsPreference());
  const [bgDataUrl, setBgDataUrl] = createSignal(getCustomBackgroundPreference().imageDataUrl);
  const [bgName, setBgName] = createSignal(getCustomBackgroundPreference().imageName);
  const [bgOpacity, setBgOpacity] = createSignal(String(getCustomBackgroundPreference().opacity));
  const [bgSurfaceOpacity, setBgSurfaceOpacity] = createSignal(
    String(getCustomBackgroundPreference().surfaceOpacity),
  );
  const [fontSize, setFontSize] = createSignal(String(getCacheBrowserFontSizePreference()));
  const [pageSizeLimit, setPageSizeLimit] = createSignal(String(getCachePageSizePreference()));
  const [bgBusy, setBgBusy] = createSignal(false);
  const [bgError, setBgError] = createSignal("");

  // ── 首页记忆 ──
  const [historyLimit, setHistoryLimit] = createSignal(String(getHomeHistoryRetentionLimit()));
  const [jobLimit, setJobLimit] = createSignal(String(getHomeJobRetentionLimit()));

  // ── 关于 ──
  const [coreVersion, setCoreVersion] = createSignal("");
  const [coreAuthor, setCoreAuthor] = createSignal("");
  const [latestVersion, setLatestVersion] = createSignal("");
  const [updateAvail, setUpdateAvail] = createSignal(false);
  const [checkingVer, setCheckingVer] = createSignal(true);
  const [verError, setVerError] = createSignal("");

  // ── 日志开关 ──
  // GalTransl.log：写在当前打开项目的 config.common.saveLog（项目级）
  const [saveGalTranslLog, setSaveGalTranslLog] = createSignal(false);
  const [galLogLoading, setGalLogLoading] = createSignal(false);
  const [galLogError, setGalLogError] = createSignal("");
  // 日志级别：写在当前打开项目的 config.common.loggingLevel（项目级）
  const [loggingLevel, setLoggingLevel] = createSignal("info");
  const [logLevelLoading, setLogLevelLoading] = createSignal(false);
  const [logLevelError, setLogLevelError] = createSignal("");
  // api_calls.log：写在后端全局 AppSettings.writeApiCallLog（默认不写，与后端一致）
  const [writeApiCallLog, setWriteApiCallLog] = createSignal(false);
  const [apiLogLoading, setApiLogLoading] = createSignal(false);
  const [apiLogSaving, setApiLogSaving] = createSignal(false);
  const [apiLogError, setApiLogError] = createSignal("");

  // ── 大阶段独立 API 接入（common.stageBackends，随当前项目 config 保存） ──
  // 阶段清单（/api/pipeline-stages 派生卡片字段；后端不可达时退回旧 4 键，界面仍可用）
  const [pipelineStages, setPipelineStages] = createSignal<PipelineStageInfo[]>([]);
  const stageFields = () => buildStageBackendFields(pipelineStages());
  // 各阶段引用的全局 API 配置名（空串 = 跟随任务主配置）
  const [stageValues, setStageValues] = createSignal<Record<string, string>>({});
  const [stageLoading, setStageLoading] = createSignal(false);
  const [stageSaving, setStageSaving] = createSignal(false);
  const [stageSaveError, setStageSaveError] = createSignal("");
  // 全局 API 配置名下拉选项（「API 配置」页增删改名后经事件刷新）
  const [stageProfileNames, setStageProfileNames] = createSignal<string[]>([]);
  // 可用性检测结果（键 = 阶段槽位 key）
  const [stageChecking, setStageChecking] = createSignal(false);
  const [stageResults, setStageResults] = createSignal<Record<string, ModelCheckStageResult>>({});
  const [stageCheckMessage, setStageCheckMessage] = createSignal("");
  const [stageCheckOk, setStageCheckOk] = createSignal(true);
  // 保存串行链：下拉快速连续变更时按序「读最新配置 → 合并 → 写回」，避免并发 PUT 乱序覆盖
  let stageSaveChain: Promise<void> = Promise.resolve();
  // 读取序号：快速切换项目时丢弃旧项目的迟到响应，防止旧值覆盖新项目状态/写回串台
  let stageLoadToken = 0;
  // 检测序号：切项目/重新载入会使在途检测作废，迟到的检测响应不得回填
  let stageCheckToken = 0;

  onMount(() => {
    fetchVersion()
      .then((v) => {
        setCoreVersion(v.version);
        setCoreAuthor(v.author ?? "awei808");
      })
      .catch(() => {});

    fetchVersionCheck()
      .then((res) => {
        setCoreVersion(res.version);
        setLatestVersion(res.latest_version ?? "");
        setUpdateAvail(res.update_available);
      })
      .catch((e: Error) => setVerError(e.message))
      .finally(() => setCheckingVer(false));

    // 加载后端全局日志开关（api_calls.log）
    setApiLogLoading(true);
    fetchAppSettings()
      .then((s) => setWriteApiCallLog(s.writeApiCallLog ?? false))
      .catch(() => {})
      .finally(() => setApiLogLoading(false));

    // 大阶段独立 API：全局 API 配置名下拉选项 + 阶段清单（失败静默回退兜底清单）
    void loadStageProfileNames();
    fetchPipelineStages()
      .then((data) => setPipelineStages(data.stages ?? []))
      .catch(() => setPipelineStages([]));
  });

  // ── 大阶段独立 API：处理函数 ──

  async function loadStageProfileNames() {
    try {
      const data = await fetchBackendProfiles();
      setStageProfileNames(Object.keys(data.profiles || {}).sort());
    } catch {
      setStageProfileNames([]);
    }
  }

  // 「API 配置」页增删改名后刷新本卡片下拉选项（与配置编辑互不影响）
  createEffect(() => {
    const handler = () => void loadStageProfileNames();
    window.addEventListener(BACKEND_PROFILES_CHANGE_EVENT, handler);
    onCleanup(() => window.removeEventListener(BACKEND_PROFILES_CHANGE_EVENT, handler));
  });

  /** 读取项目配置中的 common.stageBackends 原始 map（写回合并基底，保留手写的非字符串值） */
  function readStageBackendsRaw(raw: unknown): Record<string, unknown> {
    const config = (raw ?? {}) as Record<string, unknown>;
    const common = (config["common"] as Record<string, unknown> | undefined) ?? {};
    const map = common["stageBackends"];
    if (map && typeof map === "object" && !Array.isArray(map)) {
      return { ...(map as Record<string, unknown>) };
    }
    return {};
  }

  /** 读取各阶段引用的字符串值（供下拉回显；缺省/类型异常时按空对象处理） */
  function readStageBackends(raw: unknown): Record<string, string> {
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(readStageBackendsRaw(raw))) {
      if (typeof v === "string") out[k] = v;
    }
    return out;
  }

  // 切换当前项目/配置名后重新读取各阶段引用（与 GalTransl.log 开关同款触发口径）
  createEffect(() => {
    const pid = appState.activeProjectId;
    if (!pid || appState.configNameDetecting) return;
    void loadStageBackends(pid, getActiveConfigFileName());
  });

  async function loadStageBackends(projectId: string, configFileName: string) {
    const token = ++stageLoadToken;
    // 任何（重）载入都使在途检测作废：清空结果后旧检测响应不得回填
    stageCheckToken += 1;
    setStageLoading(true);
    setStageSaveError("");
    try {
      const res = await fetchProjectConfig(projectId, configFileName);
      // 项目快速切换时丢弃旧项目的迟到响应，避免旧值回显/串台
      if (token !== stageLoadToken) return;
      setStageValues(readStageBackends(res.config));
      // 切项目/配置后清空上一份检测结果，避免张冠李戴
      setStageResults({});
      setStageCheckMessage("");
      setStageCheckOk(true);
    } catch (e) {
      if (token === stageLoadToken) {
        // 读取失败同样清残留：不得显示/编辑/检测上一项目遗留的引用值
        setStageValues({});
        setStageResults({});
        setStageCheckMessage("");
        setStageCheckOk(true);
        setStageSaveError(`读取大阶段独立 API 失败：${getErrorMessage(e)}`);
      }
    } finally {
      if (token === stageLoadToken) setStageLoading(false);
    }
  }

  /** 写入单个阶段的 API 配置名（空串 = 跟随任务主配置）；乐观更新本地后串行落盘 */
  function setStageBackend(stage: string, name: string) {
    setStageValues((prev) => ({ ...prev, [stage]: name }));
    const pid = appState.activeProjectId;
    if (!pid) return;
    // 入链即快照值与配置名：链路实际执行时项目可能已切换，
    // 不能读执行时的全局状态（否则会把新项目的值/配置名写进旧项目）
    const snapshot = { values: { ...stageValues() }, configFileName: getActiveConfigFileName() };
    stageSaveChain = stageSaveChain.then(() => persistStageBackends(pid, snapshot));
  }

  async function persistStageBackends(
    projectId: string,
    snapshot: { values: Record<string, string>; configFileName: string }
  ) {
    setStageSaving(true);
    setStageSaveError("");
    try {
      // 读最新配置再合并，避免覆盖其他字段；卡外未知键与手写非字符串值原样保留
      const res = await fetchProjectConfig(projectId, snapshot.configFileName);
      const config = { ...(res.config ?? {}) } as Record<string, unknown>;
      const common = { ...((config["common"] as Record<string, unknown> | undefined) ?? {}) };
      common["stageBackends"] = { ...readStageBackendsRaw(res.config), ...snapshot.values };
      config["common"] = common;
      await updateProjectConfig(projectId, { config, config_file_name: snapshot.configFileName });
    } catch (e) {
      setStageSaveError(`保存大阶段独立 API 失败：${getErrorMessage(e)}`);
    } finally {
      setStageSaving(false);
    }
  }

  /** 检测全部阶段引用的 API 配置（复用 /check-stage-models，同一 profile 只探活一次） */
  async function runStageCheck() {
    const pid = appState.activeProjectId;
    if (!pid || stageChecking()) return;
    const token = ++stageCheckToken;
    setStageChecking(true);
    setStageCheckMessage("");
    setStageResults({});
    try {
      // 先等挂起的保存落盘，保证后端读到的是用户刚选的引用
      await stageSaveChain;
      // 等待/检测期间切了项目（载入会推进序号）则本次检测作废
      if (token !== stageCheckToken || appState.activeProjectId !== pid) return;
      const res = await checkStageModelsAvailability({
        projectId: pid,
        configFileName: getActiveConfigFileName(),
      });
      if (token !== stageCheckToken) return;
      const map: Record<string, ModelCheckStageResult> = {};
      for (const s of res.stages ?? []) map[s.stage] = s;
      setStageResults(map);
      // 阶段行已就地展示逐项结果；仅整体消息（未配置提示/请求级失败）进横幅
      setStageCheckOk(res.ok);
      setStageCheckMessage((res.stages ?? []).length === 0 ? (res.message ?? "") : "");
    } catch (e) {
      if (token !== stageCheckToken) return;
      setStageCheckOk(false);
      setStageCheckMessage(getErrorMessage(e) || "检测请求失败");
    } finally {
      if (token === stageCheckToken) setStageChecking(false);
    }
  }

  /** 单阶段检测结果样式：跳过重复检测 → 灰、可用 → 绿、失败 → 红 */
  function stageResultClass(r: ModelCheckStageResult): string {
    if (r.available < 0) return "settings-hint";
    return r.ok ? "settings-check-ok" : "settings-error";
  }

  const hasConfiguredStage = () =>
    Object.values(stageValues()).some((v) => v.trim() !== "");

  // ── 处理函数 ──

  function applyTheme(mode: ThemeMode) {
    const next = setThemeModePreference(mode);
    setTheme(next);
    // 切换 data-theme（system 模式由 theme 模块监听系统偏好）
    applyThemePreference();
  }

  function applyHideConsole(enabled: boolean) {
    setHideConsole(setHideBackendConsolePreference(enabled));
  }

  function applyShowShortcutButtons(enabled: boolean) {
    setShowShortcutButtons(setShowShortcutButtonsPreference(enabled));
  }

  function applyFontSize(raw: string) {
    setFontSize(String(setCacheBrowserFontSizePreference(Number(raw) || NaN)));
  }

  function applyPageSizeLimit(raw: string) {
    // 注意：不能写 Number(raw) || NaN，否则合法的 0 会被当成 falsy 转成 NaN，
    // 进而被 normalizeCachePageSize 回退为默认值 2000，导致"设为 0 不生效"。
    setPageSizeLimit(String(setCachePageSizePreference(raw.trim() === "" ? NaN : Number(raw))));
  }

  function applyHistoryLimit(raw: string) {
    setHistoryLimit(String(setHomeHistoryRetentionLimit(Number(raw) || NaN)));
  }

  function applyJobLimit(raw: string) {
    setJobLimit(String(setHomeJobRetentionLimit(Number(raw) || NaN)));
  }

  function applyBgOpacity(raw: string) {
    // 注意：不能写 Number(raw) || NaN，否则合法的 0 会被当成 falsy 转成 NaN，
    // 进而被 normalize 回退为默认值，导致"设为 0 不生效"（同 applyPageSizeLimit）。
    const val = raw.trim() === "" ? NaN : Number(raw);
    const cur = getCustomBackgroundPreference();
    try {
      const next = setCustomBackgroundPreference({
        ...cur,
        opacity: val,
      });
      setBgOpacity(String(next.opacity));
    } catch {
      setBgError("保存背景设置失败");
    }
  }

  function applyBgSurfaceOpacity(raw: string) {
    const cur = getCustomBackgroundPreference();
    // 空串按无效处理；0 低于下限 18 会被 normalize 钳制到下限，属预期行为
    const val = raw.trim() === "" ? NaN : Number(raw);
    try {
      const next = setCustomBackgroundPreference({
        ...cur,
        surfaceOpacity: val,
      });
      setBgSurfaceOpacity(String(next.surfaceOpacity));
    } catch {
      setBgError("保存背景设置失败");
    }
  }

  async function handleBgPick() {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/*";
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) return;
      if (!file.type.startsWith("image/")) {
        setBgError("请选择图片文件");
        return;
      }
      setBgBusy(true);
      setBgError("");
      try {
        const dataUrl = await compressImageToDataUrl(file);
        const cur = getCustomBackgroundPreference();
        const next = setCustomBackgroundPreference({
          imageDataUrl: dataUrl,
          imageName: file.name,
          opacity: cur.opacity,
          surfaceOpacity: cur.surfaceOpacity,
        });
        setBgDataUrl(next.imageDataUrl);
        setBgName(next.imageName);
        setBgOpacity(String(next.opacity));
        setBgSurfaceOpacity(String(next.surfaceOpacity));
      } catch (err) {
        const isQuota = err instanceof DOMException && err.name === "QuotaExceededError";
        setBgError(isQuota ? "图片过大，请选择更小的图片" : getErrorMessage(err) || "保存背景失败");
      } finally {
        setBgBusy(false);
      }
    };
    input.click();
  }

  function handleBgClear() {
    const next = clearCustomBackgroundPreference();
    setBgDataUrl(next.imageDataUrl);
    setBgName(next.imageName);
    setBgOpacity(String(next.opacity));
    setBgSurfaceOpacity(String(next.surfaceOpacity));
    setBgError("");
  }

  // 切换当前项目/配置名后，重新从项目 YAML 读取 GalTransl.log 开关
  createEffect(() => {
    const pid = appState.activeProjectId;
    if (!pid || appState.configNameDetecting) return;
    void loadGalTranslLogState(pid, getActiveConfigFileName());
  });

  // 处理 ActivityBar 快捷按钮发起的滚动定位（异步渲染完成后执行并清除标记）
  createEffect(() => {
    const target = appState.settingsScrollTarget;
    if (!target) return;
    requestAnimationFrame(() => {
      const el = document.getElementById(target);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "start" });
        setAppState("settingsScrollTarget", null);
      }
    });
  });

  async function loadGalTranslLogState(projectId: string, configFileName: string) {
    setGalLogLoading(true);
    setGalLogError("");
    try {
      const res = await fetchProjectConfig(projectId, configFileName);
      const config = (res.config ?? {}) as Record<string, unknown>;
      const common = (config["common"] as Record<string, unknown> | undefined) ?? {};
      setSaveGalTranslLog(Boolean(common["saveLog"] ?? false));
      setLoggingLevel(String(common["loggingLevel"] ?? "info"));
    } catch (e) {
      setGalLogError(`读取 GalTransl.log 设置失败：${getErrorMessage(e)}`);
    } finally {
      setGalLogLoading(false);
    }
  }

  async function applyGalTranslLog(enabled: boolean) {
    const pid = appState.activeProjectId;
    if (!pid) return;
    const configFileName = getActiveConfigFileName();
    setGalLogError("");
    try {
      // 读最新配置再合并，避免覆盖其他字段
      const res = await fetchProjectConfig(pid, configFileName);
      const config = { ...(res.config ?? {}) } as Record<string, unknown>;
      const common = { ...((config["common"] as Record<string, unknown> | undefined) ?? {}) };
      common["saveLog"] = enabled;
      config["common"] = common;
      await updateProjectConfig(pid, { config, config_file_name: configFileName });
      setSaveGalTranslLog(enabled);
    } catch (e) {
      setGalLogError(`保存 GalTransl.log 设置失败：${getErrorMessage(e)}`);
    }
  }

  async function applyLoggingLevel(level: string) {
    const pid = appState.activeProjectId;
    if (!pid) return;
    const configFileName = getActiveConfigFileName();
    setLogLevelError("");
    setLogLevelLoading(true);
    try {
      // 读最新配置再合并，避免覆盖其他字段
      const res = await fetchProjectConfig(pid, configFileName);
      const config = { ...(res.config ?? {}) } as Record<string, unknown>;
      const common = { ...((config["common"] as Record<string, unknown> | undefined) ?? {}) };
      common["loggingLevel"] = level;
      config["common"] = common;
      await updateProjectConfig(pid, { config, config_file_name: configFileName });
      setLoggingLevel(level);
    } catch (e) {
      setLogLevelError(`保存日志级别失败：${getErrorMessage(e)}`);
    } finally {
      setLogLevelLoading(false);
    }
  }

  async function applyApiCallLog(enabled: boolean) {
    setApiLogSaving(true);
    setApiLogError("");
    try {
      const cur = await fetchAppSettings();
      const next = { ...cur, writeApiCallLog: enabled };
      await updateAppSettings(next);
      setWriteApiCallLog(enabled);
    } catch (e) {
      setApiLogError(`保存 api_calls.log 设置失败：${getErrorMessage(e)}`);
    } finally {
      setApiLogSaving(false);
    }
  }

  return (
    <div class="page page-settings">
      <h2 class="page-title">设置</h2>
      <p class="page-description">管理应用配置、后端连接与日志。</p>

      <div class="settings-content">
        {/* ── 1. AI API 调用接口相关 ── */}
        <section class="settings-section">
          <div class="settings-section-header">
            <h3>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "ai-api")!.title}</h3>
            <p>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "ai-api")!.desc}</p>
          </div>

          <div
            class="settings-field"
            style="cursor:pointer"
            onClick={() => navigateTo("backend-profiles")}
          >
            <span class="settings-label">API 配置</span>
            <span class="settings-about-value settings-about-link">管理 API 地址与模型 →</span>
          </div>

          {/* ── 大阶段独立 API 接入（common.stageBackends，随当前项目 config 保存） ── */}
          <div class="settings-subheader" id="settings-stage-backends">
            <h4>大阶段独立 API 接入</h4>
            <p>
              各阶段可各自使用不同的全局 API 配置（「API 配置」页创建）；写入当前项目
              config.common.stageBackends，变更即保存。默认跟随任务主配置（翻译控制台所选）；
              元数据类子阶段（全局分析/术语表/文件级元数据/剧情路线图/批次划分）未单独指定时
              回退到「元数据阶段（旧键）」，旧键也为空则跟随任务主配置。阶段配置里的 proxy
              不生效，统一使用任务级代理。引用的配置被删除后任务将启动失败，请同步更新此处。
            </p>
          </div>
          <Show when={!appState.activeProjectId}>
            <div class="settings-hint">请先打开一个项目，才能配置与检测大阶段独立 API。</div>
          </Show>
          <For each={stageFields()}>
            {(f) => {
              const current = () => stageValues()[f.key] ?? "";
              const result = () => stageResults()[f.key];
              return (
                <div class="settings-field settings-field--column">
                  <span class="settings-label">
                    {f.label}
                    <span class="settings-hint-inline">（{f.key}）</span>
                  </span>
                  <select
                    class="settings-select"
                    data-stage-key={f.key}
                    disabled={f.reserved || !appState.activeProjectId || stageLoading()}
                    value={current()}
                    onChange={(e) => setStageBackend(f.key, e.currentTarget.value)}
                  >
                    <option value="">（跟随任务主配置）</option>
                    <Show when={current() && !stageProfileNames().includes(current())}>
                      <option value={current()}>{current()}</option>
                    </Show>
                    <For each={stageProfileNames()}>
                      {(name) => <option value={name}>{name}</option>}
                    </For>
                  </select>
                  <Show when={f.desc}>
                    <p class="settings-hint">{f.desc}</p>
                  </Show>
                  <Show when={result()}>
                    <p class={stageResultClass(result()!)} data-stage-result={f.key}>
                      {result()!.message}
                    </p>
                  </Show>
                </div>
              );
            }}
          </For>
          <div class="settings-field settings-field--column">
            <span class="settings-label">
              可用性检测
              <span class="settings-hint-inline">
                （逐个真实请求各阶段引用的 API 配置；同一配置只探测一次）
              </span>
            </span>
            <div class="settings-bg-row">
              <button
                class="btn btn--sm"
                disabled={!appState.activeProjectId || stageChecking() || !hasConfiguredStage()}
                onClick={() => void runStageCheck()}
              >
                {stageChecking() ? "检测中…" : "检测全部阶段"}
              </button>
              <Show when={stageSaving()}>
                <span class="settings-hint-inline">保存中…</span>
              </Show>
            </div>
            <Show when={stageSaveError()}>
              <div class="settings-error">{stageSaveError()}</div>
            </Show>
            <Show when={stageCheckMessage()}>
              <div class={stageCheckOk() ? "settings-hint" : "settings-error"}>
                {stageCheckMessage()}
              </div>
            </Show>
          </div>

          <div class="settings-field" style="cursor:pointer" onClick={() => navigateTo("plugins")}>
            <span class="settings-label">插件管理</span>
            <span class="settings-about-value settings-about-link">查看已安装插件 →</span>
          </div>
          <div class="settings-field" style="cursor:pointer" onClick={() => navigateTo("prompt-templates")}>
            <span class="settings-label">提示词模板</span>
            <span class="settings-about-value settings-about-link">编辑默认提示词 →</span>
          </div>
          <div
            class="settings-field"
            style="cursor:pointer; border-bottom:none"
            onClick={() => navigateTo("mcp")}
          >
            <span class="settings-label">MCP 服务与门禁</span>
            <span class="settings-about-value settings-about-link">配置 H 门禁与工具开关 →</span>
          </div>
        </section>

        {/* ── 2. 后端服务配置 ── */}
        <section class="settings-section" id="settings-section-backend">
          <div class="settings-section-header">
            <h3>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "backend")!.title}</h3>
            <p>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "backend")!.desc}</p>
          </div>
          <div
            class="settings-field"
            classList={{ "settings-field--disabled": !appState.activeProjectId }}
            style="cursor:pointer; border-bottom:none"
            onClick={() => {
              if (appState.activeProjectId) navigateTo("project-config");
            }}
          >
            <span class="settings-label">编辑后端与问题修复配置</span>
            <span class="settings-about-value settings-about-link">翻译/元数据/修复后端 →</span>
          </div>
        </section>

        {/* ── 3. 前端显示相关 ── */}
        <section class="settings-section">
          <div class="settings-section-header">
            <h3>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "display")!.title}</h3>
            <p>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "display")!.desc}</p>
          </div>

          <div class="settings-field">
            <span class="settings-label">主题模式</span>
            <select
              class="field__input settings-control"
              value={themeMode()}
              onChange={(e) => applyTheme(e.currentTarget.value as ThemeMode)}
            >
              <option value="light-flat">浅色-扁平</option>
              <option value="dark-flat">深色-扁平</option>
              <option value="light-vivid">浅色-鲜艳</option>
              <option value="dark-vivid">深色-鲜艳</option>
              <option value="system">跟随系统</option>
            </select>
          </div>

          <div class="settings-field">
            <span class="settings-label">隐藏服务端控制台</span>
            <label class="settings-toggle">
              <input
                type="checkbox"
                checked={hideConsole()}
                onChange={(e) => applyHideConsole(e.currentTarget.checked)}
              />
              <span class="settings-toggle-knob" />
            </label>
          </div>

          <div class="settings-field">
            <span class="settings-label">显示左侧快捷按钮</span>
            <label class="settings-toggle">
              <input
                type="checkbox"
                checked={showShortcutButtons()}
                onChange={(e) => applyShowShortcutButtons(e.currentTarget.checked)}
              />
              <span class="settings-toggle-knob" />
            </label>
            <p class="settings-hint">控制「后端设置（项目设置）」「问题检测项」两个快捷按钮的显示。</p>
          </div>

          <div class="settings-field">
            <span class="settings-label">自定义背景</span>
            <div class="settings-bg-row">
              <span class="settings-bg-name" title={bgName() || "尚未选择图片"}>
                {bgName() || "尚未选择图片"}
              </span>
              <button class="btn btn--sm" onClick={handleBgPick} disabled={bgBusy()}>
                {bgBusy() ? "处理中…" : bgDataUrl() ? "更换图片" : "选择图片"}
              </button>
              <button
                class="btn btn--sm"
                onClick={handleBgClear}
                disabled={!bgDataUrl() || bgBusy()}
              >
                清除
              </button>
            </div>
            <Show when={bgError()}>
              <div class="settings-error">{bgError()}</div>
            </Show>
          </div>

          <div class="settings-field">
            <span class="settings-label">背景透明度</span>
            <div class="settings-opacity">
              <input
                type="range"
                min={CUSTOM_BACKGROUND_OPACITY_MIN}
                max={CUSTOM_BACKGROUND_OPACITY_MAX}
                value={bgOpacity()}
                onInput={(e) => {
                  setBgOpacity(e.currentTarget.value);
                  applyBgOpacity(e.currentTarget.value);
                }}
              />
              <input
                type="number"
                class="field__input settings-number-sm"
                min={CUSTOM_BACKGROUND_OPACITY_MIN}
                max={CUSTOM_BACKGROUND_OPACITY_MAX}
                value={bgOpacity()}
                onInput={(e) => setBgOpacity(e.currentTarget.value)}
                onBlur={() => applyBgOpacity(bgOpacity())}
                onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLElement).blur()}
              />
            </div>
          </div>

          <div class="settings-field">
            <span class="settings-label">容器不透明度</span>
            <div class="settings-opacity">
              <input
                type="range"
                min={CUSTOM_BACKGROUND_SURFACE_OPACITY_MIN}
                max={CUSTOM_BACKGROUND_SURFACE_OPACITY_MAX}
                value={bgSurfaceOpacity()}
                onInput={(e) => {
                  setBgSurfaceOpacity(e.currentTarget.value);
                  applyBgSurfaceOpacity(e.currentTarget.value);
                }}
              />
              <input
                type="number"
                class="field__input settings-number-sm"
                min={CUSTOM_BACKGROUND_SURFACE_OPACITY_MIN}
                max={CUSTOM_BACKGROUND_SURFACE_OPACITY_MAX}
                value={bgSurfaceOpacity()}
                onInput={(e) => setBgSurfaceOpacity(e.currentTarget.value)}
                onBlur={() => applyBgSurfaceOpacity(bgSurfaceOpacity())}
                onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLElement).blur()}
              />
            </div>
          </div>

          <div class="settings-field">
            <span class="settings-label">缓存与问题字号</span>
            <div class="settings-opacity">
              <input
                type="range"
                min={CACHE_BROWSER_FONT_SIZE_MIN}
                max={CACHE_BROWSER_FONT_SIZE_MAX}
                value={fontSize()}
                onInput={(e) => {
                  setFontSize(e.currentTarget.value);
                  applyFontSize(e.currentTarget.value);
                }}
              />
              <input
                type="number"
                class="field__input settings-number-sm"
                min={CACHE_BROWSER_FONT_SIZE_MIN}
                max={CACHE_BROWSER_FONT_SIZE_MAX}
                value={fontSize()}
                onInput={(e) => setFontSize(e.currentTarget.value)}
                onBlur={() => applyFontSize(fontSize())}
                onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLElement).blur()}
              />
            </div>
          </div>

          <div class="settings-field">
            <span class="settings-label">每页条目显示数量</span>
            <input
              type="number"
              class="field__input settings-control settings-number"
              min={CACHE_PAGE_SIZE_MIN}
              max={CACHE_PAGE_SIZE_MAX}
              value={pageSizeLimit()}
              onInput={(e) => setPageSizeLimit(e.currentTarget.value)}
              onBlur={() => applyPageSizeLimit(pageSizeLimit())}
              onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLElement).blur()}
            />
            <p class="settings-hint">0 = 不分页，一次性显示全部条目；默认 2000。</p>
          </div>

          <div class="settings-hint">
            {bgDataUrl() ? "已启用自定义背景。" : "未设置自定义背景。"}
            主题、背景和容器透明度设置会即时生效。
          </div>

          {/* 首页记忆保留（并入前端显示相关） */}
          <div class="settings-subheader">
            <h4>首页记忆保留</h4>
            <p>控制首页历史项目与翻译任务列表保留条数。</p>
          </div>

          <div class="settings-field">
            <span class="settings-label">历史项目保留条数</span>
            <input
              type="number"
              class="field__input settings-control settings-number"
              min={HOME_LIST_LIMIT_MIN}
              max={HOME_LIST_LIMIT_MAX}
              value={historyLimit()}
              onInput={(e) => setHistoryLimit(e.currentTarget.value)}
              onBlur={() => applyHistoryLimit(historyLimit())}
              onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLElement).blur()}
            />
          </div>

          <div class="settings-field">
            <span class="settings-label">翻译任务保留条数</span>
            <input
              type="number"
              class="field__input settings-control settings-number"
              min={HOME_LIST_LIMIT_MIN}
              max={HOME_LIST_LIMIT_MAX}
              value={jobLimit()}
              onInput={(e) => setJobLimit(e.currentTarget.value)}
              onBlur={() => applyJobLimit(jobLimit())}
              onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLElement).blur()}
            />
          </div>

          <div class="settings-hint">
            取值范围 {HOME_LIST_LIMIT_MIN}-{HOME_LIST_LIMIT_MAX}。超出范围会自动修正。
          </div>
        </section>

        {/* ── 4. 日志相关 ── */}
        <section class="settings-section">
          <div class="settings-section-header">
            <h3>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "log")!.title}</h3>
            <p>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "log")!.desc}</p>
          </div>

          <div
            class="settings-field"
            classList={{ "settings-field--disabled": !appState.activeProjectId }}
          >
            <span class="settings-label">
              GalTransl.log 写入文件
              <span class="settings-hint-inline">（写入当前项目 config.common.saveLog）</span>
            </span>
            <label class="settings-toggle">
              <input
                type="checkbox"
                checked={saveGalTranslLog()}
                disabled={!appState.activeProjectId || galLogLoading()}
                onChange={(e) => void applyGalTranslLog(e.currentTarget.checked)}
              />
              <span class="settings-toggle-knob" />
            </label>
          </div>
          <Show when={galLogError()}>
            <div class="settings-error">{galLogError()}</div>
          </Show>
          <Show when={!appState.activeProjectId}>
            <div class="settings-hint">请先打开一个项目，才能设置 GalTransl.log 写入。</div>
          </Show>

          <div
            class="settings-field"
            classList={{ "settings-field--disabled": !appState.activeProjectId }}
          >
            <span class="settings-label">
              日志级别
              <span class="settings-hint-inline">（写入当前项目 config.common.loggingLevel）</span>
            </span>
            <select
              class="settings-select"
              value={loggingLevel()}
              disabled={!appState.activeProjectId || logLevelLoading()}
              onChange={(e) => void applyLoggingLevel(e.currentTarget.value)}
            >
              <option value="debug">debug（最详细）</option>
              <option value="info">info（常规）</option>
              <option value="warning">warning（仅警告）</option>
            </select>
          </div>
          <Show when={logLevelError()}>
            <div class="settings-error">{logLevelError()}</div>
          </Show>
          <Show when={!appState.activeProjectId}>
            <div class="settings-hint">请先打开一个项目，才能设置日志级别。</div>
          </Show>

          <div class="settings-field">
            <span class="settings-label">
              api_calls.log 写入文件
              <span class="settings-hint-inline">（后端全局设置，保存后立即生效于后续翻译请求；已运行的翻译任务需重启才完全生效）</span>
            </span>
            <label class="settings-toggle">
              <input
                type="checkbox"
                checked={writeApiCallLog()}
                disabled={apiLogLoading() || apiLogSaving()}
                onChange={(e) => void applyApiCallLog(e.currentTarget.checked)}
              />
              <span class="settings-toggle-knob" />
            </label>
          </div>
          <Show when={apiLogError()}>
            <div class="settings-error">{apiLogError()}</div>
          </Show>

          <div class="settings-field">
            <span class="settings-label">
              error.log 写入文件
              <span class="settings-hint-inline">（始终写入，不可关闭）</span>
            </span>
            <label class="settings-toggle">
              <input type="checkbox" checked={true} disabled={true} readOnly={true} />
              <span class="settings-toggle-knob" />
            </label>
          </div>
        </section>

        {/* ── 5. 缓存 / 校对 / 字典相关 ── */}
        <section class="settings-section">
          <div class="settings-section-header">
            <h3>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "cache")!.title}</h3>
            <p>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "cache")!.desc}</p>
          </div>
          <div
            class="settings-field"
            classList={{ "settings-field--disabled": !appState.activeProjectId }}
            style="cursor:pointer; border-bottom:none"
            onClick={() => {
              if (appState.activeProjectId) navigateTo("project-config");
            }}
          >
            <span class="settings-label">编辑缓存 / 校对 / 字典</span>
            <span class="settings-about-value settings-about-link">缓存、问题检测、字典 →</span>
          </div>
        </section>

        {/* ── 关于 ── */}
        <section class="settings-section">
          <div class="settings-section-header">
            <h3>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "about")!.title}</h3>
            <p>{APP_SETTINGS_TAXONOMY.find((s) => s.id === "about")!.desc}</p>
          </div>

          <div class="settings-about-list">
            <div class="settings-about-row">
              <span class="settings-about-label">项目主页</span>
              <a
                class="settings-about-value settings-about-link"
                href={PROJECT_HOMEPAGE}
                target="_blank"
                rel="noreferrer noopener"
              >
                {PROJECT_HOMEPAGE}
              </a>
            </div>
            <div class="settings-about-row">
              <span class="settings-about-label">当前版本</span>
              <span class="settings-about-value">{coreVersion() || "—"}</span>
            </div>
            <div class="settings-about-row">
              <span class="settings-about-label">更新状态</span>
              <span class="settings-about-value">
                {checkingVer()
                  ? "检查中…"
                  : updateAvail() && latestVersion()
                    ? `发现新版本 v${latestVersion()}`
                    : "已是最新版本"}
              </span>
            </div>
            <Show when={updateAvail() && latestVersion()}>
              <div class="settings-about-row">
                <span class="settings-about-label">更新下载</span>
                <a
                  class="settings-about-value settings-about-link"
                  href={`${PROJECT_HOMEPAGE}/releases/latest`}
                  target="_blank"
                  rel="noreferrer noopener"
                >
                  前往最新发布页
                </a>
              </div>
            </Show>
            <div class="settings-about-row">
              <span class="settings-about-label">作者</span>
              <span class="settings-about-value">{coreAuthor() || "awei808"}</span>
            </div>
          </div>

          <Show when={verError()}>
            <div class="settings-hint">更新检查失败: {verError()}</div>
          </Show>
        </section>
      </div>
    </div>
  );
}
