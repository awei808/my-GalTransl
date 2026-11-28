/**
 * 侧栏文件树 tooltip 文案验证
 *
 * 背景：树节点 tooltip 曾恒按后端 is_metadata 显示「元数据文件（校对审核将以元数据
 * 模式打开）」，但 gendic_cache/、aftertrans_cache/、fix_report/ 三类程序产物点击后
 * 会被校对页 blocked 模式拦截（toast「不支持在校对页打开」），tooltip 承诺与行为不符。
 * 现改为：tooltip 文案以 modeInfoOf（path 判定，与校对页实际打开行为同口径）为准——
 * blocked → 「程序产物，不支持在校对页打开」；metadata → 元数据文案；translate → 相对路径。
 * is_metadata（后端树标记）继续独立驱动「元数据」徽标。
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, cleanup } from "@solidjs/testing-library";
import { SidebarPanel } from "../components/SidebarPanel";
import { setAppState } from "../stores/appStore";
import { modeInfoOf } from "../lib/reviewModes";
import type { FileNode } from "../lib/api/types";

vi.mock("../lib/api/project", () => ({
  searchCache: vi.fn(),
  replaceCache: vi.fn(),
  fetchProjectProblems: vi.fn(),
  fetchProjectAltTranslations: vi.fn(),
  deleteCacheFiles: vi.fn(),
  fetchProjectFiles: vi.fn(),
  revealInFileManager: vi.fn(),
  recheckAllCacheProblems: vi.fn(),
  fetchRecheckAllStatus: vi.fn(),
}));

vi.mock("../lib/api/general", () => ({
  fetchProblemTypes: vi.fn(),
}));

vi.mock("../lib/cacheWatcher", () => ({
  startCacheWatcher: vi.fn(),
  stopCacheWatcher: vi.fn(),
}));

/** 构造含目录层级的树：翻译缓存 / 元数据 / 三类程序产物目录各一 */
const TREE: FileNode[] = [
  {
    name: "pass3_cache",
    path: "pass3_cache",
    is_file: false,
    size: 0,
    modified: "",
    children: [
      { name: "t01.txt.json", path: "pass3_cache/t01.txt.json", is_file: true, size: 10, modified: "" },
    ],
  },
  {
    name: "pass1_cache",
    path: "pass1_cache",
    is_file: false,
    size: 0,
    modified: "",
    children: [
      {
        name: "t01.txt.json.meta.json",
        path: "pass1_cache/t01.txt.json.meta.json",
        is_file: true,
        size: 10,
        modified: "",
        is_metadata: true,
      },
    ],
  },
  {
    name: "gendic_cache",
    path: "gendic_cache",
    is_file: false,
    size: 0,
    modified: "",
    children: [
      {
        name: "segments-b0.json",
        path: "gendic_cache/segments-b0.json",
        is_file: true,
        size: 10,
        modified: "",
        is_metadata: true,
      },
    ],
  },
  {
    name: "fix_report",
    path: "fix_report",
    is_file: false,
    size: 0,
    modified: "",
    children: [
      {
        name: "latest.json",
        path: "fix_report/latest.json",
        is_file: true,
        size: 10,
        modified: "",
        is_metadata: true,
      },
    ],
  },
];

const BLOCKED_TITLE = "程序产物，不支持在校对页打开";
const META_TITLE = "元数据文件（校对审核将以元数据模式打开）";

/** 文件节点默认折叠：依次选中各文件，借 FileExplorer 的自动展开 effect 展开祖先目录链 */
async function renderExpanded() {
  render(() => <SidebarPanel />);
  for (const p of [
    "pass3_cache/t01.txt.json",
    "pass1_cache/t01.txt.json.meta.json",
    "gendic_cache/segments-b0.json",
    "fix_report/latest.json",
  ]) {
    setAppState("activeFilePath", p);
  }
  await vi.waitFor(() => {
    expect(document.querySelectorAll(".tree-row").length).toBeGreaterThanOrEqual(8);
  });
}

beforeEach(() => {
  setAppState({
    activeProjectId: "projA",
    activeView: "review",
    sidebarOpen: true,
    sidebarTab: "explorer",
    activeFilePath: null,
    dirtyFiles: [],
    cacheTree: TREE,
  });
});

afterEach(() => {
  cleanup();
  setAppState("cacheTree", []);
});

describe("modeInfoOf（lib/reviewModes 直引）程序产物分类回归", () => {
  it("blocked 三类目录判定不变（迁移自 ReviewPage 的纯函数）", () => {
    expect(modeInfoOf("gendic_cache/segments-b0.json").mode).toBe("blocked");
    expect(modeInfoOf("aftertrans_cache/t01.txt.json").mode).toBe("blocked");
    expect(modeInfoOf("fix_report/latest.json").mode).toBe("blocked");
    expect(modeInfoOf("pass3_cache/sub/gendic_cache/x.json").mode).toBe("translate");
  });
});

describe("侧栏文件树 tooltip", () => {
  it("blocked 程序产物显示「程序产物，不支持在校对页打开」，不承诺元数据模式", async () => {
    await renderExpanded();
    const blocked = document.querySelectorAll(`[title="${BLOCKED_TITLE}"]`);
    // gendic_cache 与 fix_report 两类节点均按 blocked 文案提示
    expect(blocked.length).toBe(2);
    expect(document.querySelectorAll(`[title="${META_TITLE}"]`).length).toBe(1);
  });

  it("真元数据文件保留元数据文案；翻译缓存显示相对路径；目录恒显示相对路径", async () => {
    await renderExpanded();
    expect(document.querySelector('[title="pass3_cache/t01.txt.json"]')).not.toBeNull();
    // 目录节点（is_file=false）不受 modeInfoOf 影响，title 为相对路径
    expect(document.querySelector('[title="fix_report"]')).not.toBeNull();
    expect(document.querySelector('[title="pass1_cache"]')).not.toBeNull();
  });

  it("is_metadata 仍独立驱动「元数据」徽标（含 blocked 三类目录，与 tooltip 解耦）", async () => {
    await renderExpanded();
    // 后端树标记：pass1 meta + gendic + fix_report 三节点均为 is_metadata=true
    expect(document.querySelectorAll(".file-tree-tag").length).toBe(3);
  });
});
