import { createSignal, createEffect, createMemo, onCleanup, Show, For, Switch, Match, untrack } from "solid-js";
import {
  appState,
  setAppState,
  getActiveConfigFileName,
  navigateTo,
  createFileToastTracker,
  type ModelCheckState,
} from "../../stores/appStore";
import { toast } from "../../stores/toastStore";
import { getErrorMessage, isApiTimeoutError } from "../../lib/errors";
import { confirm } from "../../stores/confirmStore";
import {
  fetchProjectRuntime,
  fetchProjectFixReport,
  clearRuntimeNotices,
  stopProjectTranslation,
} from "../../lib/api/project";
import { fetchTranslators, submitJob, checkModelAvailability, checkBatchSize, fetchInputStats } from "../../lib/api/general";
import { decodeProjectDir } from "../../lib/api/client";
import { resolveSelectedBackendProfile, getSelectedBackendProfileJobPayload, getGitSuggestAcknowledged, setGitSuggestAcknowledged } from "../../lib/api/preferences";
import { projectName } from "../home/homeUtils";
import { formatElapsed, formatTimeOfDay, formatTimestamp } from "../../lib/format";
import { pickTranslationPreview } from "../../lib/previewSelection";
import { BackendPicker } from "../../components/BackendPicker";
import { GuideLink } from "../../components/GuideLink";
import { FixReportPanel } from "../../components/FixReportPanel";
import type {
  ModelCheckResult,
  ProjectRuntimeResponse,
  TranslatorOption,
  TTFTPreview,
  FixReportResponse,
} from "../../lib/api/types";

/* ── 步骤指示器 ── */
function StepIndicator(props: { stage: string; index: number; total: number }) {
  const dots = () => {
    const arr: ("done" | "current" | "pending")[] = [];
    for (let i = 0; i < props.total; i++) {
      if (i < props.index) arr.push("done");
      else if (i === props.index) arr.push("current");
      else arr.push("pending");
    }
    return arr;
  };

  return (
    <div class="step-indicator">
      <div class="step-dots">
        {dots().map((s, i) => (
          <div class={`step-dot step-dot--${s}`} title={`步骤 ${i + 1}/${props.total}`} />
        ))}
      </div>
      <span class="step-label">
        {props.stage || "等待中"} ({props.index + 1}/{props.total})
      </span>
    </div>
  );
}

/* ── 统计数据行 ── */
function StatRow(props: { label: string; value: string | number; tone?: "error" | "default" }) {
  return (
    <div class="stat-row">
      <span class="stat-label">{props.label}</span>
      <span class={`stat-value ${props.tone === "error" ? "stat-value--error" : ""}`}>
        {props.value}
      </span>
    </div>
  );
}

/* ── 任务类型 → 中文标签（用于 toast 命名，必须包含任务类型）── */
function taskTypeLabel(translator: string): string {
  switch (translator) {
    case "ForGal-json-translate":
    case "ForGal-json":
      return "文件翻译";
    case "ForImproveTranslation":
      return "译文质量改进";
    case "ForFileMetaData":
      return "文件级元数据";
    case "ForBatchMetaData":
      return "批次级元数据";
    case "ForGlobalPrompt":
      return "全局分析";
    case "ForGal-full-pipeline":
      return "完整流水线";
    case "GenDic":
      return "术语表生成";
    default:
      return translator || "翻译任务";
  }
}

/* ── 文件描述：单文件显示文件名；批次模式显示“当前文件 X 第 N/M 批次” ── */
function fileDesc(
  rt: ProjectRuntimeResponse | null,
  filename: string,
): string {
  const batch = rt?.current_batch ?? 0;
  const total = rt?.batch_total ?? 0;
  if (batch > 0 && total > 0) {
    return `当前文件 ${filename} 第 ${batch}/${total} 批次`;
  }
  return `文件 ${filename}`;
}

/* ── 文件进度阶段绿矩形的悬停名称（key 与后端 stages[].key 对应）── */
const FILE_STAGE_LABELS: Record<string, string> = {
  meta: "文件级元数据",
  batch: "批次级元数据",
  trans: "翻译执行",
  proofread: "校对",
};
function stageChipLabel(key: string): string {
  return `${FILE_STAGE_LABELS[key] || key} 已完成`;
}

/* ── 翻译控制台 ── */
export function TranslateConsole() {
  const [runtime, setRuntime] = createSignal<ProjectRuntimeResponse | null>(null);
  const [translators, setTranslators] = createSignal<TranslatorOption[]>([]);
  // 后端清单拉取失败（后端未运行/接口失败）：与「尚未加载完」区分，避免首帧误显示失败态
  const [translatorsFailed, setTranslatorsFailed] = createSignal(false);
  const [running, setRunning] = createSignal(false);
  const [submitting, setSubmitting] = createSignal(false);

  // 模型可用性检测状态（全局持久，见 appStore.modelCheck，避免组件重挂后重复检测/丢失结果）
  const modelCheckState = () => appState.modelCheck.state;
  const modelCheckResult = () => appState.modelCheck.result;
  const setModelCheckState = (s: ModelCheckState) =>
    setAppState("modelCheck", "state", s);
  const setModelCheckResult = (r: ModelCheckResult | null) =>
    setAppState("modelCheck", "result", r);
  let checkingToken = 0; // 防止并发/过期响应覆盖最新结果
  let retryTimer: ReturnType<typeof setTimeout> | undefined; // 自动重试定时器
  const MAX_AUTO_RETRIES = 3; // 错误状态下最多自动重试 3 次

  let pollTimer: ReturnType<typeof setInterval> | undefined;
  let pollErrorCount = 0;
  // prevJobStatus 已提升为全局 appState.prevJobStatus（见 appStore），避免切回页面时误弹“已开始”

  // 右侧面板标签切换
  type PanelTab = "assembled" | "errors" | "files" | "flow" | "fixreport";
  const [panelTab, setPanelTab] = createSignal<PanelTab>("assembled");

  // 修复/改进报告（本次任务）：任务完成转换时拉取并 toast 摘要；打开标签页时按需刷新
  const [fixReport, setFixReport] = createSignal<FixReportResponse | null>(null);
  let fixReportSeq = 0; // 防过期响应覆盖；切项目/新任务开始时使旧响应失效
  let fixReportProject = ""; // 报告所属项目的 id（base64url token），切项目时据此清空
  const loadFixReport = (projectId: string, announce: boolean) => {
    const seq = ++fixReportSeq;
    fetchProjectFixReport(projectId)
      .then((res) => {
        if (seq !== fixReportSeq || appState.activeProjectId !== projectId) return;
        setFixReport(res);
        fixReportProject = projectId;
        if (announce && (res.total ?? 0) > 0) {
          toast.success(
            `本次共修复/改进 ${res.total} 条，涉及 ${res.files?.length ?? 0} 个文件（详见右侧"修复报告"）`,
          );
        }
      })
      .catch(() => {});
  };
  const openFixReportTab = () => {
    setPanelTab("fixreport");
    const pid = appState.activeProjectId;
    if (pid) loadFixReport(pid, false);
  };

  // 左侧提示词面板：多 worker 动态 tab 板块
  const [promptWorkerTab, setPromptWorkerTab] = createSignal<string | null>(null);
  const promptPreviews = () => runtime()?.prompt_previews ?? {};
  const promptWorkerIds = () =>
    Object.keys(promptPreviews()).sort((a, b) => Number(a) - Number(b));
  const activePromptWorkerId = () => promptWorkerTab() ?? promptWorkerIds()[0];
  const activePromptSnapshot = () => promptPreviews()[activePromptWorkerId()];
  // 流式首字状态灯：按 worker_id 隔离，渲染颜色 + TTFT 数值
  const ttftStates = () => runtime()?.ttft_states ?? {};
  const ttftOf = (wid: string) => ttftStates()[wid];
  // 状态灯颜色映射（与后端 TTFTStatus 对应）
  const ttftColor = (status: string) => {
    switch (status) {
      case "WAITING":
      case "RETRYING":
        return "var(--ttft-waiting, #f0a020)";
      case "FIRST_TOKEN":
        return "var(--ttft-ok, #2ec26a)";
      case "CANCELLED":
        return "var(--ttft-cancel, #888)";
      default:
        return "var(--ttft-idle, #3a3f4b)";
    }
  };
  // 状态灯文字（badge 正文与 tab 圆点 hover title 共用口径）；COMPLETED 为请求成功
  // 完成态，ttft_ms 由后端保留。IDLE（尚无条目或任务结束清空后）表示无进行中的请求
  const ttftText = (t: TTFTPreview | undefined): string => {
    const status = t?.status ?? "IDLE";
    const msText = t?.ttft_ms != null ? `首字 ${t.ttft_ms.toFixed(0)}ms` : "";
    switch (status) {
      case "WAITING":
        return "等待首字…";
      case "RETRYING":
        return "重试中…";
      case "FIRST_TOKEN":
        return msText;
      case "COMPLETED":
        return msText ? `已完成 · ${msText}` : "已完成";
      case "CANCELLED":
        return "已取消";
      default:
        return "空闲";
    }
  };
  // 多 worker 并发时按 worker_id 隔离的最新结果预览快照（key 为 worker 标识）；
  // 非 worker 上下文的后端（元数据、全局分析、GenDic 等）统一写入公共 key "-1"
  const translationPreviews = () => runtime()?.translation_previews ?? {};
  // 选中板块可能还没出结果，或本阶段后端根本不在 worker 上下文（写公共 key "-1"）：
  // 依次回退，避免这类后端的结果被遮蔽（口径见 lib/previewSelection）
  const activeTranslationPreview = () =>
    pickTranslationPreview(translationPreviews(), activePromptWorkerId());
  // 多 worker 并发时，从各 worker 提示词快照聚合正在处理的文件（去重保序）
  const activeFiles = createMemo(() => {
    const seen = new Set<string>();
    const files: string[] = [];
    for (const wid of promptWorkerIds()) {
      const fname = promptPreviews()[wid]?.filename;
      if (fname && !seen.has(fname)) {
        seen.add(fname);
        files.push(fname);
      }
    }
    return files;
  });
  // 正在处理的文件集合（basename 归一化，兼容与 file_totals 显示名的口径差异）
  const activeFileSet = createMemo(
    () => new Set(activeFiles().map((f) => f.split("/").pop() ?? f))
  );
  // worker 列表变化（增/减/清空）时自动修正选中 tab，避免悬空
  createEffect(() => {
    const ids = promptWorkerIds();
    if (ids.length === 0) {
      setPromptWorkerTab(null);
      return;
    }
    const cur = promptWorkerTab();
    if (!cur || !ids.includes(cur)) setPromptWorkerTab(ids[0]);
  });

  // 文件级 toast 追踪（开始 / 出错 / 完成）已提升为全局 appState.fileToastTracker：
  // 切页会卸载重建本组件（Switch 无 keep-alive），组件局部 Set 会清空并对
  // 已完成/进行中的文件重复弹窗，全局快照跨重挂保留

  // 仅在项目打开时轮询
  createEffect(() => {
    const pid = appState.activeProjectId;
    if (!pid) {
      setRuntime(null);
      setLastValidPercent(0);
      setRunning(false);
      setAppState("prevJobStatus", "");
      clearInterval(pollTimer);
      pollTimer = undefined;
      return;
    }

    const projectId = pid;
    // 切换项目：清空上一项目的修复报告，避免串项目显示
    if (fixReportProject && fixReportProject !== projectId) {
      setFixReport(null);
      fixReportProject = "";
    }

    async function poll() {
      try {
        const rt = await fetchProjectRuntime(projectId);
        // await 期间可能已切换项目：仅当仍是本项目时才应用结果，避免旧数据污染 runtime/prevJobStatus
        if (appState.activeProjectId !== projectId) return;
        pollErrorCount = 0;
        setRuntime(rt);
        // 一次性提示：后端流水线阶段告知（如术语表跳过/生成），toast 后清除避免重复
        if (rt.notices && rt.notices.length > 0) {
          rt.notices.forEach((n) => toast.info(n));
          void clearRuntimeNotices(projectId).catch(() => {});
        }
        const status = rt.job?.status;
        // pending（已排队）/ running 都视为运行中，确保有反馈与停止按钮
        setRunning(status === "running" || status === "pending");

        const taskType = taskTypeLabel(rt.job?.translator ?? "");

        // ── 文件级 toast：开始 / 出错 / 完成（仅运行中检测，避免重复）──
        // 追踪器位于全局 store（此处已在 await 之后，读取不会进入 effect 依赖）
        const tracker = appState.fileToastTracker;
        if (status === "running" && rt.files) {
          for (const f of rt.files) {
            const prev = tracker.snapshot.get(f.filename);
            const prevTranslated = prev ? prev.translated : 0;
            const prevFailed = prev ? prev.failed : 0;
            const translatedNow = f.translated;
            const failedNow = f.failed;
            const isComplete = f.total > 0 && translatedNow >= f.total;
            // 开始：已翻译从 0 变为 >0（且尚未完成，避免缓存命中的文件误报“开始”）
            if (!isComplete && translatedNow > 0 && prevTranslated === 0 && !tracker.started.has(f.filename)) {
              tracker.started.add(f.filename);
              toast.info(`【${taskType}】${fileDesc(rt, f.filename)} 开始翻译`);
            }
            // 出错：失败条数从 0 变为 >0
            if (failedNow > 0 && prevFailed === 0 && !tracker.failed.has(f.filename)) {
              tracker.failed.add(f.filename);
              toast.error(`【${taskType}】${fileDesc(rt, f.filename)} 翻译出错（${failedNow} 条失败）`);
            }
            // 完成：全部条目翻译完
            if (isComplete && !tracker.completed.has(f.filename)) {
              tracker.completed.add(f.filename);
              toast.success(`【${taskType}】${fileDesc(rt, f.filename)} 翻译完成`);
            }
            tracker.snapshot.set(f.filename, { translated: translatedNow, failed: failedNow });
          }
        }
        // 非运行中时重置追踪
        if (!status || status !== "running") {
          setAppState("fileToastTracker", createFileToastTracker());
        }

        // ── 任务级 toast：状态变更通知；失败时主动停止任务 ──
        // 用 untrack 读 prevJobStatus 避免隐式依赖导致 effect 重跑、timer 泄漏
        if (status && untrack(() => appState.prevJobStatus) !== status) {
          if (status === "running") {
            toast.info(`【${taskType}】翻译任务已开始`);
            // 新任务开始：清掉上一轮的修复报告展示（本次报告待任务收尾后重新拉取），
            // 并使在途的旧报告响应过期，避免清空后被回填
            if (untrack(() => fixReport())) {
              untrack(() => setFixReport(null));
              fixReportProject = "";
            }
            fixReportSeq++;
          } else if (status === "completed") {
            toast.success(`【${taskType}】翻译任务已完成`);
            // 修复/改进报告：完成后拉取，有内容时 toast 摘要（明细见"修复报告"标签页）
            loadFixReport(projectId, true);
          } else if (status === "failed") {
            toast.error(`【${taskType}】翻译失败: ${rt.job?.error || "未知错误"}`);
            // 主动停止任务，清理后端残留进程
            stopProjectTranslation(projectId)
              .then(() => {})
              .catch(() => {});
          } else if (status === "cancelled") {
            toast.info(`【${taskType}】翻译任务已取消`);
          }
        }
        if (status) setAppState("prevJobStatus", status);
      } catch {
        pollErrorCount++;
        if (pollErrorCount === 3) {
          toast.warning("后端连接异常，请检查后端是否运行");
        }
      }
    }

    poll();
    pollTimer = setInterval(poll, 3000);
    // 效应重跑前清理旧闹钟，保证 timer 唯一
    onCleanup(() => {
      clearInterval(pollTimer);
      pollTimer = undefined;
    });

    // 翻译器列表只加载一次；失败标记供 BackendPicker 区分「加载中」与「加载失败」
    if (translators().length === 0) {
      fetchTranslators()
        .then((list) => {
          setTranslators(list);
          setTranslatorsFailed(false);
          ensureBackendSelection(list);
        })
        .catch(() => setTranslatorsFailed(true));
    } else {
      ensureBackendSelection(translators());
    }
  });

  // 校验当前选中的后端是否仍有效：无效（空或不在列表）则回退到第一个。
  // 用全局 store 保存选中，避免组件重挂丢失、切项目后失效。
  function ensureBackendSelection(list: TranslatorOption[]) {
    if (list.length === 0) return;
    const cur = appState.selectedBackend;
    if (!cur || !list.some((t) => t.name === cur)) {
      setAppState("selectedBackend", list[0].name);
    }
  }

  onCleanup(() => {
    clearInterval(pollTimer);
    clearTimeout(retryTimer);
  });

  // 主动检测所选后端的模型可用性
  let autoRetryCount = 0;
  async function runModelCheck(isAutoRetry = false) {
    const pid = appState.activeProjectId;
    const backend = appState.selectedBackend;
    if (!pid || !backend) return;
    // 记录正在检测的后端+项目，供“切回页面不重复检测”判定
    setAppState("modelCheck", { backend, projectId: pid });
    // 自动重试仅对 error 状态触发
    if (isAutoRetry && modelCheckState() !== "error") return;

    const realPath = decodeProjectDir(pid);
    if (!realPath) return;
    // 统一使用程序全局「API 配置」中的令牌进行检测（不再读项目自身 config.yaml 的 tokens）
    const { name, profile } = resolveSelectedBackendProfile(realPath);

    const token = ++checkingToken;
    setModelCheckState("checking");
    setModelCheckResult(null);
    try {
      const res = await checkModelAvailability({
        projectId: pid,
        translator: backend,
        configFileName: getActiveConfigFileName(),
        backendProfile: name,
        backendProfileData: profile ?? undefined,
      });
      if (token !== checkingToken) return; // 已有更新的请求，丢弃本次
      setModelCheckResult(res);
      if (!res.applicable) {
        setModelCheckState("na"); // 本地/特殊端点，无需 token 检测
      } else {
        setModelCheckState(res.ok ? "ok" : "error");
      }
      // 检测成功或不再适用，清除重试状态
      autoRetryCount = 0;
      clearTimeout(retryTimer);
      retryTimer = undefined;
    } catch (e) {
      if (token !== checkingToken) return;
      // 408 = 前端主动 abort。模型慢时后端可能仍在探活，不能当「模型不可用」呈现，
      // 更不能自动重试（重试会让后端再跑一轮完整检测，负载叠加）
      const timedOut = isApiTimeoutError(e);
      setModelCheckResult({
        ok: false,
        applicable: true,
        available: 0,
        total: 0,
        engine: backend,
        message: timedOut
          ? "检测超时：所选模型响应较慢，后端可能仍在检测。稍后重试，或换用响应更快的模型。"
          : getErrorMessage(e) || "检测请求失败",
      });
      setModelCheckState("error");
      // 错误状态下自动重试（最多 MAX_AUTO_RETRIES 次，间隔 10 秒）；超时除外
      if (!timedOut && !isAutoRetry && autoRetryCount < MAX_AUTO_RETRIES) {
        autoRetryCount++;
        retryTimer = setTimeout(() => runModelCheck(true), 10000);
      }
    }
  }

  // 后端变化（或项目打开、切换后端、配置名解析完成）时主动触发一次检测。
  // 注意：这里刻意不依赖 isRunning()——否则任务一取消(running 翻转为 false)
  // 就会重跑检测，而刚取消时后端可能正处于收尾态，检测瞬败会被误判为
  // “模型可用性检测失败”并触发自动重试。手动停止由 handleStop 单独处理。
  createEffect(() => {
    const pid = appState.activeProjectId;
    const backend = appState.selectedBackend;
    void appState.activeConfigFileName; // 依赖：真实配置名解析完成后重跑检测
    if (!pid || !backend) return;
    // 同一 backend+project 已有检测结果（非 idle）时跳过——
    // 避免切回翻译控制台组件重挂后重复触发检测。
    const mc = appState.modelCheck;
    if (mc.projectId === pid && mc.backend === backend && mc.state !== "idle") {
      return;
    }
    runModelCheck();
  });

  function handleStart() {
    const pid = appState.activeProjectId;
    if (!pid || !appState.selectedBackend) {
      toast.warning("请先选择后端并打开项目");
      return;
    }
    // 检测未通过（且确实适用 token 检测）时，二次确认后再启动
    if (modelCheckState() === "error" && modelCheckResult()?.applicable) {
      confirm
        .show({
          title: "模型可用性未通过",
          message: `检测显示：${modelCheckResult()!.message}。仍要启动翻译任务吗？`,
          tone: "warning",
        })
        .then((r) => {
          if (r.confirmed) doSubmitAfterGitHint();
        });
      return;
    }
    // 批次划分预检：文件行数超过最大可自然划分范围时，先让用户确认是否继续划分
    const backend = appState.selectedBackend;
    if (backend === "ForGal-full-pipeline" || backend === "ForBatchMetaData") {
      checkBatchSize({
        projectId: pid,
        translator: backend,
        configFileName: getActiveConfigFileName(),
      })
        .then((r) => {
          if (r.applicable && r.oversize_files.length > 0) {
            const list = r.oversize_files
              .slice(0, 8)
              .map((f) => `${f.filename}（${f.lines} 行）`)
              .join("\n");
            const more =
              r.oversize_files.length > 8
                ? `\n…等共 ${r.oversize_files.length} 个文件`
                : "";
            confirm
              .show({
                title: "批次划分范围超限",
                message: `以下文件行数超过最大可自然划分范围（${r.max_natural_lines} 行）：\n${list}${more}\n\n继续划分可能导致部分批次过大。是否仍要继续？`,
                tone: "warning",
              })
              .then((res) => {
                if (res.confirmed) doSubmitAfterGitHint();
              });
          } else {
            doSubmitAfterGitHint();
          }
        })
        .catch(() => doSubmitAfterGitHint()); // 预检失败不阻断翻译
      return;
    }
    doSubmitAfterGitHint();
  }

  // git 管理建议预检：输入目录超阈值且本项目未确认过时弹窗提示，确认后记录并继续提交
  function doSubmitAfterGitHint() {
    const pid = appState.activeProjectId;
    if (!pid || getGitSuggestAcknowledged(pid)) {
      doSubmit();
      return;
    }
    fetchInputStats(pid)
      .then((stats) => {
        if (!stats.suggest_git) {
          doSubmit();
          return;
        }
        const mb = (stats.total_bytes / 1048576).toFixed(1);
        confirm
          .show({
            title: "建议使用 git 管理",
            message: `检测到输入文件共 ${mb} MB。较大的翻译项目建议在项目目录启用 git 管理（翻译缓存与输出均为本地产物），便于误操作后回滚。仍要启动翻译吗？`,
            tone: "info",
            confirmText: "仍要启动",
            cancelText: "取消",
          })
          .then((r) => {
            if (r.confirmed) {
              setGitSuggestAcknowledged(pid);
              doSubmit();
            }
          });
      })
      .catch(() => doSubmit()); // 体积统计失败不阻断翻译
  }

  function doSubmit() {
    const pid = appState.activeProjectId;
    if (!pid || !appState.selectedBackend) return;
    if (submitting()) return; // 防止重复点击
    // project_dir 必须是真实路径，不能是 base64 编码
    const realPath = decodeProjectDir(pid);
    if (!realPath) {
      toast.error("项目路径解析失败");
      return;
    }
    setSubmitting(true);
    submitJob({
      project_dir: realPath,
      config_file_name: getActiveConfigFileName(),
      translator: appState.selectedBackend,
      // 统一使用程序全局「API 配置」中的令牌进行翻译（不再读项目自身 config.yaml 的 tokens）
      ...getSelectedBackendProfileJobPayload(realPath),
    })
      .then(() => toast.success("翻译任务已提交，正在启动…"))
      .catch((e) => toast.error(`提交失败: ${e.message}`))
      .finally(() => setSubmitting(false));
  }

  function handleStop() {
    const pid = appState.activeProjectId;
    if (!pid) return;

    confirm
      .show({
        title: "停止翻译",
        message: "确定要停止当前翻译任务吗？",
        tone: "warning",
      })
      .then((r) => {
        if (r.confirmed) {
          // 用户主动停止：清除任何待触发的自动重试，避免被误判为“模型检测失败”而重试
          clearTimeout(retryTimer);
          retryTimer = undefined;
          autoRetryCount = 0;
          stopProjectTranslation(pid)
            .then(() => toast.info("翻译已停止"))
            .catch((e: Error) => toast.error(`停止失败: ${e.message}`));
        }
      });
  }

  // 后端下拉的「点击外部收起 / Esc 收起」已下沉到 BackendPicker 内部

  const summary = createMemo(() => runtime()?.summary);
  // 进度兜底：后端沿用旧 file_totals 时 percent 有效；极端 total=0 时保留上一帧值避免进度条闪烁
  const [lastValidPercent, setLastValidPercent] = createSignal(0);
  const displayPercent = createMemo(() => {
    const pct = summary()?.percent ?? 0;
    if (pct > 0) setLastValidPercent(pct);
    return pct > 0 ? pct : lastValidPercent();
  });
  const hasProject = () => !!appState.activeProjectId;
  const isRunning = () => running();
  // 当前项目真实路径（用于顶部标题展示，base64 pid 需解码）
  const projectDir = () => decodeProjectDir(appState.activeProjectId ?? "");

  // 标签数据
  const errors = () => runtime()?.recent_errors ?? [];
  const fileProgress = () => runtime()?.files ?? [];
  const errorCount = () => errors().length;
  const fileCount = () => fileProgress().length;

  // 已用时显示的每秒时钟：仅运行中走秒；结束后按 finished_at 冻结，无需持续计时
  const [elapsedTick, setElapsedTick] = createSignal(Date.now());
  createEffect(() => {
    if (!isRunning()) return;
    const timer = setInterval(() => setElapsedTick(Date.now()), 1000);
    onCleanup(() => clearInterval(timer));
  });

  // 检测状态文案
  const modelCheckText = () => {
    const s = modelCheckState();
    const r = modelCheckResult();
    if (s === "checking") return "检测中…";
    if (s === "na") return "本地 / 特殊端点，无需检测";
    // 大阶段独立 API（stageBackends）检测失败摘要：附在主检测结果后提醒用户（跳过重复检测的不算失败）
    const stageFail = () => {
      const failed = (r?.stages ?? []).filter((x) => !x.ok && x.available >= 0);
      return failed.length
        ? `；阶段检测失败：${failed.map((x) => `${x.stage}(${x.profile})`).join("、")}`
        : "";
    };
    if (s === "ok") return (r ? `可用 ${r.available}/${r.total}` : "可用") + stageFail();
    if (s === "error") {
      const base = r ? r.message : "检测失败";
      const stagePart = stageFail();
      if (autoRetryCount > 0 && autoRetryCount < MAX_AUTO_RETRIES) {
        return `${base}${stagePart} · ${10}s 后自动重试 (${autoRetryCount}/${MAX_AUTO_RETRIES})`;
      }
      return base + stagePart;
    }
    return "";
  };

  return (
    <div class="page page-translate">
      <Show
        when={hasProject()}
        fallback={
          <div class="translate-empty">
            <p>请先打开翻译项目</p>
          </div>
        }
      >
        {/* ── 顶部统计区 4:1 ── */}
        <div class="translate-header">
          <div class="translate-stats">
            <div class="translate-title" title={projectDir()}>
              <span class="translate-title-label">项目</span>
              <span class="translate-title-name">{projectName(projectDir())}</span>
            </div>
            <div class="stats-grid">
              <StatRow label="总行数" value={summary()?.total ?? "—"} />
              <StatRow
                label="已翻译"
                value={summary() ? `${summary()!.translated} / ${summary()!.total}` : "—"}
              />
              <StatRow label="进度" value={summary() ? `${summary()!.percent.toFixed(1)}%` : "—"} />
              <StatRow
                label="失败条目"
                value={summary()?.failed ?? "—"}
                tone={summary() && summary()!.failed > 0 ? "error" : "default"}
              />
              <StatRow
                label="问题条目"
                value={summary()?.problems ?? "—"}
                tone={summary() && summary()!.problems > 0 ? "error" : "default"}
              />
            </div>
            {/* 进度条 */}
            <div class="progress-bar-container">
              <div
                class="progress-bar-fill"
                style={{
                  width: `${displayPercent()}%`,
                }}
              />
            </div>
            {/* 步骤指示器 */}
            <StepIndicator
              stage={runtime()?.stage ?? ""}
              index={runtime()?.stage_index ?? 0}
              total={runtime()?.stage_total ?? 1}
            />
            <div class="stats-row-secondary">
              <Show when={summary()}>
                <span>速度: {summary()!.translation_speed_lpm.toFixed(1)} 条/分钟</span>
                <Show when={summary()!.eta_seconds != null}>
                  <span>ETA: {formatETA(summary()!.eta_seconds!)}</span>
                </Show>
                {/* 已用时：运行中每秒走秒，结束后按 finished_at 冻结为总耗时 */}
                <Show when={runtime()?.job?.started_at}>
                  <span title="本任务已运行时长">
                    已用时:{" "}
                    {formatElapsed(
                      runtime()!.job!.started_at,
                      runtime()!.job!.finished_at,
                      elapsedTick(),
                    )}
                  </span>
                </Show>
                {/* 多 worker 并发指示（活跃 / 已配置） */}
                <span class="worker-info" title="并发 worker：活跃 / 已配置">
                  并发
                  <span class="worker-bar">
                    <span
                      class="worker-bar-fill"
                      style={{
                        width: `${
                          summary()!.workers_configured > 0
                            ? (summary()!.workers_active / summary()!.workers_configured) * 100
                            : 0
                        }%`,
                      }}
                    />
                  </span>
                  <b>{summary()!.workers_active}</b> / {summary()!.workers_configured}
                </span>
              </Show>
              <Show
                when={activeFiles().length > 1}
                fallback={
                  <Show when={runtime()?.current_file}>
                    <span class="current-file">当前文件: {runtime()!.current_file}</span>
                  </Show>
                }
              >
                {/* 并行文件列表：两行内省略，hover 显示完整 */}
                <span class="current-file current-file--multi" title={activeFiles().join("\n")}>
                  并行处理: {activeFiles().join("、")}
                </span>
              </Show>
              {/* 路线图工作台等入口下发的文件子集任务：显示执行范围 */}
              <Show when={(runtime()?.job?.file_filter?.length ?? 0) > 0}>
                <span
                  class="current-file"
                  title={(runtime()?.job?.file_filter ?? []).join("\n")}
                >
                  文件范围: 仅 {runtime()!.job!.file_filter!.length} 个文件
                </span>
              </Show>
            </div>
          </div>

          {/* ── 右侧操作区 ── */}
          <div class="translate-actions">
            <div class="backend-selector">
              <Show when={!isRunning()}>
                <BackendPicker
                  translators={translators()}
                  loadFailed={translatorsFailed()}
                  value={appState.selectedBackend}
                  onSelect={(name) => setAppState("selectedBackend", name)}
                />
                <button class="btn btn--primary" onClick={handleStart} disabled={submitting()}>
                  {submitting() ? "提交中…" : "启动流程"}
                </button>
              </Show>
              <Show when={isRunning()}>
                <button class="btn btn--danger" onClick={handleStop}>
                  停止翻译
                </button>
              </Show>
            </div>

            {/* 使用指南入口 */}
            <GuideLink guide="03-translate-console.md" />

            {/* 模型可用性检测 */}
            <div class="model-check">
              <button
                class="btn btn--ghost model-check__btn"
                onClick={() => {
                  autoRetryCount = 0;
                  clearTimeout(retryTimer);
                  runModelCheck();
                }}
                disabled={modelCheckState() === "checking" || !appState.selectedBackend || isRunning()}
                title="主动检测所选后端的模型/token 可用性"
              >
                {(() => {
                  const s = modelCheckState();
                  if (s === "checking") return "检测中…";
                  if (s === "error") {
                    const suffix =
                      autoRetryCount > 0
                        ? " (" + autoRetryCount + "/" + MAX_AUTO_RETRIES + ")"
                        : "";
                    return "重新检测" + suffix;
                  }
                  return "检测可用性";
                })()}
              </button>
              <Show when={modelCheckState() !== "idle"}>
                <span class={`model-check__status model-check__status--${modelCheckState()}`}>
                  <span class="model-check__dot" />
                  <span class="model-check__text">{modelCheckText()}</span>
                </span>
                {/* 示例 key 提示：提供快捷跳转到 API 配置页 */}
                <Show when={
                  modelCheckState() === "error" &&
                  /example|示例/i.test(modelCheckResult()?.message ?? "")
                }>
                  <button
                    class="btn btn--sm btn--primary model-check__goto-config"
                    onClick={() => navigateTo("backend-profiles")}
                    title="前往 API 配置页面设置真实的 API Key"
                  >
                    去配置令牌 →
                  </button>
                </Show>
              </Show>
            </div>
          </div>
        </div>

        {/* ── 下方两栏 ── */}
        <div class="translate-body">
          <div class="translate-panel">
            <div class="panel-header">当前提示词</div>
            <Show
              when={promptWorkerIds().length > 1}
              fallback={
                <div class="panel-content">
                  {runtime()?.latest_prompt_preview || "等待翻译开始…"}
                </div>
              }
            >
              {/* 每个 worker 一个 tab，动态生成 */}
              <div class="panel-tabs panel-tabs--prompt">
                <For each={promptWorkerIds()}>
                  {(wid) => (
                    <button
                      class={`panel-tab panel-tab--sm ${activePromptWorkerId() === wid ? "panel-tab--active" : ""}`}
                      onClick={() => setPromptWorkerTab(wid)}
                    >
                      <span
                        class="ttft-dot"
                        title={ttftText(ttftOf(wid))}
                        style={{ background: ttftColor(ttftOf(wid)?.status ?? "IDLE") }}
                      />
                      Worker {Number(wid) + 1}
                    </button>
                  )}
                </For>
              </div>
              <div class="panel-content panel-content--pre">
                {activePromptSnapshot()?.preview || "等待该 Worker 提交提示词…"}
              </div>
              <Show when={activePromptSnapshot()?.filename}>
                <div class="prompt-worker-meta">
                  {activePromptSnapshot()?.filename}
                  {activePromptSnapshot()?.batch ? ` · 批次 ${activePromptSnapshot()?.batch}` : ""}
                  <Show when={ttftOf(activePromptWorkerId())} keyed>
                    {(t) => (
                      <span
                        class="ttft-badge"
                        title="首字响应时间 Time To First Token；完成后显示最近一次首字耗时"
                      >
                        <span
                          class="ttft-dot ttft-dot--sm"
                          style={{ background: ttftColor(t.status) }}
                        />
                        {" "}{ttftText(t)}
                      </span>
                    )}
                  </Show>
                </div>
              </Show>
            </Show>
          </div>
          <div class="translate-divider" />
          <div class="translate-panel">
            {/* ── 标签切换栏（左上角按钮组）── */}
            <div class="panel-tabs">
              <button
                class={`panel-tab ${panelTab() === "assembled" ? "panel-tab--active" : ""}`}
                onClick={() => setPanelTab("assembled")}
              >结果预览</button>
              <button
                class={`panel-tab ${panelTab() === "errors" ? "panel-tab--active" : ""}`}
                onClick={() => setPanelTab("errors")}
              >
                最近错误{errorCount() > 0 && <span class="panel-tab-badge">{errorCount()}</span>}
              </button>
              <button
                class={`panel-tab ${panelTab() === "files" ? "panel-tab--active" : ""}`}
                onClick={() => setPanelTab("files")}
              >
                文件进度{fileCount() > 0 && <span class="panel-tab-badge">{fileCount()}</span>}
              </button>
              <button
                class={`panel-tab ${panelTab() === "flow" ? "panel-tab--active" : ""}`}
                onClick={() => setPanelTab("flow")}
              >
                流程说明
              </button>
              <button
                class={`panel-tab ${panelTab() === "fixreport" ? "panel-tab--active" : ""}`}
                onClick={() => openFixReportTab()}
              >
                修复报告
              </button>
            </div>

            {/* ── 标签内容 ── */}
            <Switch fallback={<div class="panel-content">未知面板</div>}>
              {/* 结果预览：按 worker 分板块（与提示词栏共享 worker tab 选中态）；
                  无 worker 分板块时展示非 worker 后端的公共结果（key "-1"） */}
              <Match when={panelTab() === "assembled"}>
                <div class="panel-tabs panel-tabs--prompt">
                  <For each={promptWorkerIds()}>
                    {(wid) => (
                      <button
                        class={`panel-tab panel-tab--sm ${activePromptWorkerId() === wid ? "panel-tab--active" : ""}`}
                        onClick={() => setPromptWorkerTab(wid)}
                      >
                        Worker {Number(wid) + 1}
                      </button>
                    )}
                  </For>
                </div>
                <div class="panel-content panel-content--pre">
                  {activeTranslationPreview() ||
                    (promptWorkerIds().length > 0
                      ? "等待该 Worker 提交结果…"
                      : "暂无结果预览，运行后端后此处显示其输出")}
                </div>
              </Match>

              {/* 最近错误 */}
              <Match when={panelTab() === "errors"}>
                <div class="panel-content panel-content--scroll">
                  <Show
                    when={errors().length > 0}
                    fallback={
                      <div class="empty-state">
                        <p class="empty-state__title">最近没有错误</p>
                        <p class="empty-state__desc">接口错误、解析错误会显示在这里。</p>
                      </div>
                    }
                  >
                    <For each={errors()}>
                      {(err) => (
                        <div class="error-entry">
                          <div class="error-entry__head">
                            <span class="error-entry__kind">{err.kind}</span>
                            <span class="error-entry__file">{err.filename}</span>
                            {/* 发生时间：短格式时:分:秒，hover 显示完整日期 */}
                            <span class="error-entry__ts" title={formatTimestamp(err.ts)}>
                              {formatTimeOfDay(err.ts)}
                            </span>
                          </div>
                          <p class="error-entry__msg">{err.message}</p>
                        </div>
                      )}
                    </For>
                  </Show>
                </div>
              </Match>

              {/* 文件进度 */}
              <Match when={panelTab() === "files"}>
                <div class="panel-content panel-content--scroll">
                  <Show
                    when={fileProgress().length > 0}
                    fallback={
                      <div class="empty-state">
                        <p class="empty-state__title">暂无文件进度</p>
                        <p class="empty-state__desc">项目含输入文件后，此处显示各文件的阶段与翻译进度。</p>
                      </div>
                    }
                  >
                    <For each={fileProgress()}>
                      {(fp) => {
                        const stages = fp.stages;
                        const isStageDone = (key: string) =>
                          !!stages && stages.some((s) => s.key === key && s.done);
                        const transDone = fp.total > 0 && fp.translated >= fp.total;
                        // 进度条 = 最新阶段进度：翻译阶段用行数百分比（完成 100%）；
                        // 文件/批次元数据为二元阶段（无行级进度，完成即变绿矩形）
                        const transPct = fp.total > 0 ? Math.round((fp.translated / fp.total) * 100) : 0;
                        const pct = isStageDone("trans") ? 100 : transPct;
                        const done = transDone;
                        const active = activeFileSet().has(fp.filename.split("/").pop() ?? fp.filename);
                        // 四态：已完成 / 处理中（正在被 worker 处理）/ 排队中 / 空闲
                        const statusText = () =>
                          done ? "已完成" : (active ? "处理中" : (isRunning() ? "排队中" : ""));
                        const statusClass = done
                          ? "fp-status--done"
                          : active
                            ? "fp-status--running"
                            : "fp-status--queued";
                        return (
                          <div class="fp-row">
                            <div class="fp-info">
                              <div class="fp-info-left">
                                <span class="fp-name" title={fp.filename}>{fp.filename}</span>
                                {/* 已完成阶段绿矩形（悬停显示阶段名；校对阶段预留暂不产生） */}
                                <span class="fp-stages">
                                  <For each={(stages ?? []).filter((s) => s.done)}>
                                    {(s) => <span class="fp-stage-chip" title={stageChipLabel(s.key)} />}
                                  </For>
                                </span>
                              </div>
                              <span class={`fp-status ${statusClass}`}>
                                {statusText()}
                              </span>
                            </div>
                            <div class="fp-meta">
                              <span class="fp-count">{fp.translated}/{fp.total}</span>
                              <Show when={(fp.failed ?? 0) > 0}>
                                <span class="fp-fail">· {(fp.failed ?? 0)}失败</span>
                              </Show>
                            </div>
                            <div class="fp-bar-track">
                              <div
                                class={`fp-bar-fill ${done ? "fp-bar-fill--done" : active ? "fp-bar-fill--running" : "fp-bar-fill--queued"}`}
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                          </div>
                        );
                      }}
                    </For>
                  </Show>
                </div>
              </Match>

              {/* 流程说明 */}
              <Match when={panelTab() === "flow"}>
                <div class="panel-content panel-content--scroll flow-view">
                  <p class="flow-intro">
                    翻译项目全流程
                    <GuideLink guide="01-getting-started.md" label="详细操作见指南" />
                  </p>
                  <ol class="flow-list">
                    <li><b>准备数据</b>：导入文件，本步在创建项目时已完成</li>
                    <li><b>压缩文本</b>：把 JSON 压缩成对话格式。本步在创建项目时已完成</li>
                    <li><b>全局分析</b>：AI 通读全文，理解世界观与角色关系，生成全局提示词。可使用后端ForGlobalPrompt完成或人工创建</li>
                    <li><b>生成术语表</b>：生成gpt字典。可使用后端gendic完成或人工创建</li>
                    <li><b>文件级元数据</b>：AI 分析每个文件的剧情和角色身份，生成文件级提示词。可使用后端ForFileMetaData完成或人工创建</li>
                    <li><b>划分区间</b>：把文件按剧情拆成几个批次并生成批次级提示词。跳过本步将按照项目设置的每次请求句数来进行下步。可使用后端ForBatchMetaData完成或人工创建</li>
                    <li><b>翻译执行</b>：逐文件、逐批次交给 AI 翻译，注入全局、文件级、批次级提示词提高翻译效果（若有）。使用后端ForGalJsonTranslate完成</li>
                    <li><b>翻译后处理（AI 初步批量处理）</b>：完整流水线翻译完成后，按项目设置「AI 初步处理后端」(gpt.afterTranslation，有序数组) 逐文件按顺序执行：基本问题处理（换行修复、残留日文修复、禁用词修复、统一问题修复）、修正翻译风格（改进轮，给出备选译文）、词语色彩一致性检查（tonecheck，对照色彩基准标记色彩不符句——优先批次区间「用词色彩」标注，无标注时对照原文语气，不改译文）与色彩命中句二次复核（tonecheckagain，撤销误报，需先执行 tonecheck 产生标记）、节奏冗长检测（verbosecheck，标记同源二译/无源增补的冗长句，不改译文；可选，默认不启用）与冗长命中句二次复核（verbosecheckagain，撤销误报，需先执行 verbosecheck 产生标记）、中文通顺检测（fluencycheck，规则初筛后标记翻译腔等中文不顺句并附替换建议，不改译文；可选，默认不启用）与通顺命中句二次复核（fluencycheckagain，撤销误报，需先执行 fluencycheck 产生标记）、标注疑似错误（semcheck，标记疑似错译/漏译/串行）与命中句二次复核（semcheckagain，撤销误报，需先执行 semcheck 产生标记）；也可直接选后端 ForImproveTranslation / ForBRStation / ForJPResidue / ForBanWordFix / ForSemCheck / ForSemCheckAgain / ForToneCheck / ForToneCheckAgain / ForVerboseCheck / ForVerboseCheckAgain / ForFluencyCheck / ForFluencyCheckAgain 手动执行。元数据、翻译执行、AI 初步处理三个大阶段还可在设置页「大阶段独立 API 接入」中各自接入不同的 API 配置（common.stageBackends）。</li>
                    <li>
                      <b>校对审核</b>：在「校对审核」页面逐条检查、修改译文，常用三类手段：
                      <ul>
                        <li><b>格式与规则类问题</b>：用「只看问题句」筛出换行位置异常、单句过长等标记句逐条修正；也可再跑对应修复后端自动改（未在流水线启用时可单独运行）。</li>
                        <li><b>单句问题 AI 判定与修正</b>：检查疑似错误（semcheck）、节奏冗长（verbosecheck）、中文不顺（fluencycheck）、用词色彩（tonecheck）等 AI 标记，结合备选译文一键交换，或用「AI 精修」（双击条目空白处）修正。</li>
                        <li>
                          <b>角色一致性核对</b>：人工或接入外置 Agent（dsh），对照元数据中的角色形象、语气、说话风格，检查同一角色前后语气是否统一并修正。
                          <GuideLink guide="07-mcp.md" label="Agent 指南" />
                        </li>
                      </ul>
                      <GuideLink guide="04-review.md" label="校对指南" />
                    </li>
                    <li><b>构建输出</b>：把校对后的译文合成最终文件，导出到 output 目录。</li>
                  </ol>
                  <p class="flow-note">翻译完成后，到“校对审核”页面检查译文，改好后点“构建输出”即可。</p>
                </div>
              </Match>
              {/* 修复报告：本次任务修复/改进明细，按文件分组（数据来自 /fix-report 端点） */}
              <Match when={panelTab() === "fixreport"}>
                <div class="panel-content panel-content--scroll">
                  <FixReportPanel report={fixReport()} translators={translators()} />
                </div>
              </Match>
            </Switch>
          </div>
        </div>
      </Show>
    </div>
  );
}

function formatETA(seconds: number): string {
  if (seconds <= 0) return "计算中…";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  if (m >= 60) {
    const h = Math.floor(m / 60);
    return `${h}h ${m % 60}m`;
  }
  return `${m}分 ${s}秒`;
}
