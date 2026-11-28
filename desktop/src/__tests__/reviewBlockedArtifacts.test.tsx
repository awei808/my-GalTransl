/**
 * 校对页程序产物文件拦截验证
 *
 * 背景：后端 /files 文件树会把 gendic_cache/（GenDic 断点分片）、aftertrans_cache/
 * （阶段 8 断点标记）标记为 is_metadata 展示（fix_report/ 未标记但也出现在树中），
 * 三者均为 dict 形状单对象 JSON——modeInfoOf 若按默认 translate 处理，点击会误入
 * loadFile，以字典形状 entries 走 snapshotKey 的 list.map 抛 TypeError（被吞成
 * 「静默打开成空文件」）。本测试锁定：
 *   1. modeInfoOf 对三类程序产物目录返回 blocked，且首段目录精确匹配不误伤其它路径
 *   2. 点击程序产物 → 分派 effect 拦截：toast 提示 + 还原上一个可打开文件 + 不调翻译缓存接口
 *   3. 未打开任何文件时点击程序产物 → 提示并保持未选中空态
 *   4. 元数据文件打开时点击程序产物 → 还原回元数据文件（不触发离开确认）
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, fireEvent } from "@solidjs/testing-library";
import { ReviewPage, modeInfoOf } from "../pages/review/ReviewPage";
import { appState, setAppState } from "../stores/appStore";
import { confirm } from "../stores/confirmStore";
import { toast } from "../stores/toastStore";

vi.mock("../lib/api/project", () => ({
  fetchCacheFile: vi.fn(),
  fetchCacheHranges: vi.fn(),
  saveCacheFile: vi.fn(),
  fetchPerFileMetadata: vi.fn(),
  savePerFileMetadata: vi.fn(),
  checkCacheProblems: vi.fn(),
  fetchNameDict: vi.fn(),
  requestAiSuggest: vi.fn(),
}));

vi.mock("../lib/api/general", () => ({
  fetchProblemTypes: vi.fn(),
}));

vi.mock("../stores/confirmStore", () => ({
  confirm: { show: vi.fn() },
}));

import {
  fetchCacheFile,
  fetchCacheHranges,
  fetchPerFileMetadata,
  savePerFileMetadata,
  fetchNameDict,
} from "../lib/api/project";
import { fetchProblemTypes } from "../lib/api/general";

const FILE = "pass3_cache/t01.txt.json";
const PID = "projA";
const META_FILE = "pass1_cache/t01.txt.json.meta.json";

beforeEach(() => {
  vi.clearAllMocks();
  setAppState({
    activeProjectId: PID,
    activeConfigFileName: "config.yaml",
    activeFilePath: FILE,
    dirtyFiles: [],
    configNameDetecting: false,
    activeView: "review",
    pendingView: null,
  });
  vi.mocked(fetchCacheFile).mockResolvedValue({
    project_dir: PID,
    filename: FILE,
    entries: [{ index: 1, name: "", pre_src: "原文", post_src: "原文", pre_dst: "旧译文" }],
  });
  vi.mocked(fetchCacheHranges).mockResolvedValue({
    h_ranges: [],
    batch_exists: false,
    has_h: false,
  });
  vi.mocked(fetchNameDict).mockResolvedValue({ project_dir: PID, name_dict: {} });
  vi.mocked(fetchPerFileMetadata).mockResolvedValue({
    exists: true,
    type: "filemeta",
    filename: META_FILE,
    entry: { id: "t01", 人物: "小明" },
  });
  vi.mocked(fetchProblemTypes).mockResolvedValue([]);
});

afterEach(() => {
  vi.restoreAllMocks();
  setAppState("activeFilePath", null);
  setAppState("dirtyFiles", []);
});

describe("modeInfoOf 程序产物目录分类", () => {
  it("gendic_cache/aftertrans_cache/fix_report 下的文件（含子目录嵌套）判 blocked", () => {
    expect(modeInfoOf("gendic_cache/segments-b0.json").mode).toBe("blocked");
    expect(modeInfoOf("gendic_cache/sub/segments-b1.json").mode).toBe("blocked");
    expect(modeInfoOf("aftertrans_cache/t01.txt.json").mode).toBe("blocked");
    expect(modeInfoOf("aftertrans_cache/t01.txt.fix.json").mode).toBe("blocked");
    expect(modeInfoOf("fix_report/latest.json").mode).toBe("blocked");
    // 反斜杠路径（Windows 形态）同样识别
    expect(modeInfoOf("gendic_cache\\segments-b0.json").mode).toBe("blocked");
  });

  it("首段目录精确匹配：pass3 子目录重名（gendic_cache）不误伤，仍判 translate", () => {
    const info = modeInfoOf("pass3_cache/sub/gendic_cache/x.json");
    expect(info.mode).toBe("translate");
  });

  it("旧布局顶层文件与 pass3 翻译缓存仍判 translate（回归）", () => {
    expect(modeInfoOf("pass3_cache/t01.txt.json").mode).toBe("translate");
    expect(modeInfoOf("t01.txt.json").mode).toBe("translate");
    expect(modeInfoOf(null).mode).toBe("translate");
  });

  it("既有元数据分类不变（回归：route_analysis 先于 pass0 通用判定）", () => {
    expect(modeInfoOf("pass0_cache/route_analysis/共通线.json")).toEqual({
      mode: "metadata",
      metaType: "routeanalysis",
      sourceFile: "共通线",
    });
    expect(modeInfoOf("pass0_cache/GlobalPrompt.json")).toEqual({
      mode: "metadata",
      metaType: "globalprompt",
      sourceFile: "",
    });
    expect(modeInfoOf("pass0_cache/PlotRouteMap.json")).toEqual({
      mode: "metadata",
      metaType: "plotroute",
      sourceFile: "",
    });
    expect(modeInfoOf("pass1_cache/t01.txt.json.meta.json")).toEqual({
      mode: "metadata",
      metaType: "filemeta",
      sourceFile: "t01.txt.json",
    });
    expect(modeInfoOf("pass2_cache/t01.txt.json.batch.json")).toEqual({
      mode: "metadata",
      metaType: "batchmeta",
      sourceFile: "t01.txt.json",
    });
  });
});

describe("校对页拦截程序产物文件", () => {
  /** 渲染并等待初始译文文件加载完成（条目已渲染 → 分派 effect 已记录 lastOpenablePath） */
  async function renderLoaded() {
    const result = render(() => <ReviewPage />);
    await vi.waitFor(() => {
      expect(vi.mocked(fetchCacheFile)).toHaveBeenCalledWith(PID, FILE);
    });
    await vi.waitFor(() => {
      expect(document.querySelector(".entry-dst-input")).not.toBeNull();
    });
    return result;
  }

  it("已打开译文文件时点击程序产物 → toast 提示并还原上一个文件，不调翻译缓存接口", async () => {
    const warningSpy = vi.spyOn(toast, "warning").mockImplementation(() => "t");
    const { unmount } = await renderLoaded();
    // 模拟侧栏点击 gendic 断点分片（TreeNode onSelect 直接置 activeFilePath）
    setAppState("activeFilePath", "gendic_cache/segments-b0.json");
    await vi.waitFor(() => {
      expect(warningSpy).toHaveBeenCalled();
    });
    // 同一 flush 内还原到上一个可打开文件
    expect(appState.activeFilePath).toBe(FILE);
    // 只有初始加载那一次 fetch，被拦截的文件没有发起任何缓存读取
    expect(vi.mocked(fetchCacheFile)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetchCacheFile)).toHaveBeenCalledWith(PID, FILE);
    unmount();
  });

  it("未打开任何文件时点击程序产物 → toast 提示并保持未选中空态", async () => {
    const warningSpy = vi.spyOn(toast, "warning").mockImplementation(() => "t");
    setAppState("activeFilePath", null);
    const { unmount } = render(() => <ReviewPage />);
    setAppState("activeFilePath", "aftertrans_cache/t01.txt.json");
    await vi.waitFor(() => {
      expect(warningSpy).toHaveBeenCalled();
    });
    expect(appState.activeFilePath).toBeNull();
    expect(vi.mocked(fetchCacheFile)).not.toHaveBeenCalled();
    unmount();
  });

  it("元数据文件打开时点击程序产物 → 还原回元数据文件（不触发离开确认、不读翻译缓存）", async () => {
    const warningSpy = vi.spyOn(toast, "warning").mockImplementation(() => "t");
    const { unmount } = await renderLoaded();
    setAppState("activeFilePath", META_FILE);
    await vi.waitFor(() => {
      expect(vi.mocked(fetchPerFileMetadata)).toHaveBeenCalled();
    });
    setAppState("activeFilePath", "fix_report/latest.json");
    await vi.waitFor(() => {
      expect(warningSpy).toHaveBeenCalled();
    });
    expect(appState.activeFilePath).toBe(META_FILE);
    // 还原过程不弹「未保存的修改」确认（dirtyFiles 为空，无在途脏文件）
    expect(vi.mocked(confirm.show)).not.toHaveBeenCalled();
    expect(vi.mocked(fetchCacheFile)).toHaveBeenCalledTimes(1);
    unmount();
  });

  it("元数据有未保存修改时点击程序产物 → 还原后编辑保留，不误存不弹确认", async () => {
    const warningSpy = vi.spyOn(toast, "warning").mockImplementation(() => "t");
    const { unmount } = await renderLoaded();
    setAppState("activeFilePath", META_FILE);
    await vi.waitFor(() => {
      expect(document.querySelector(".meta-kv-value")).not.toBeNull();
    });
    // 编辑元数据字段（不触发失焦保存）→ metaDirty 置位
    const ta = document.querySelector(".meta-kv-value") as HTMLTextAreaElement;
    ta.focus();
    fireEvent.input(ta, { target: { value: "未保存的新内容" } });
    setAppState("activeFilePath", "gendic_cache/segments-b0.json");
    await vi.waitFor(() => {
      expect(warningSpy).toHaveBeenCalled();
    });
    expect(appState.activeFilePath).toBe(META_FILE);
    // 拦截不触碰元数据状态：无离开确认、无保存写盘
    expect(vi.mocked(confirm.show)).not.toHaveBeenCalled();
    expect(vi.mocked(savePerFileMetadata)).not.toHaveBeenCalled();
    // 编辑内容仍留在编辑器中（同文件外部刷新的 metaDirty 守卫跳过了还原后的自动刷新）
    expect((document.querySelector(".meta-kv-value") as HTMLTextAreaElement).value).toBe(
      "未保存的新内容",
    );
    unmount();
  });
});
