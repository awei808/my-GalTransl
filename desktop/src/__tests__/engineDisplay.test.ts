/**
 * engineDisplay 单测：展示元数据的派生与回退口径（后端 label/group/order 单源）、搜索过滤、分组排序。
 *
 * 与后端真实清单的覆盖度由根目录 tests/test_engine_display_consistency.py 直接校验
 * /api/translators 载荷（label/group/order/hidden）锁定；本文件用镜像载荷的 fixture
 * 验证派生行为：字段缺失/非法时的回退、过滤、组内按 order 排序。
 */
import { describe, expect, it } from "vitest";
import type { TranslatorOption } from "../lib/api/types";
import {
  ENGINE_HINTS,
  engineGroup,
  engineHint,
  engineShortName,
  engineTitle,
  filterEngines,
  flattenGroups,
  groupEngines,
} from "../lib/engineDisplay";

/** /api/translators 载荷的镜像 fixture（与后端目录同序）：[name, label, group, order] */
const API_ROWS: Array<[string, string, string, number]> = [
  ["ForGal-full-pipeline", "完整流水线", "translate", 0],
  ["ForGlobalPrompt", "全局分析", "analysis", 0],
  ["ForRouteAnalysis", "路线分析", "analysis", 1],
  ["ForGlobalAnalysis", "全局分析汇总", "analysis", 2],
  ["ForGal-json-translate", "翻译执行", "translate", 1],
  ["ForImproveTranslation", "译文改进", "postprocess", 0],
  ["ForBRStation", "换行修复", "postprocess", 2],
  ["ForJPResidue", "残留日文修复", "postprocess", 3],
  ["ForBanWordFix", "禁用词修复", "postprocess", 4],
  ["ForSemCheck", "语义检测", "postprocess", 5],
  ["ForSemCheckAgain", "语义复核", "postprocess", 6],
  ["ForToneCheck", "色彩检测", "postprocess", 7],
  ["ForToneCheckAgain", "色彩复核", "postprocess", 8],
  ["ForVerboseCheck", "冗长检测", "postprocess", 9],
  ["ForVerboseCheckAgain", "冗长复核", "postprocess", 10],
  ["ForFluencyCheck", "通顺检测", "postprocess", 11],
  ["ForFluencyCheckAgain", "通顺复核", "postprocess", 12],
  ["ForFixRound", "统一修复", "postprocess", 1],
  ["ForFileMetaData", "文件元数据", "analysis", 4],
  ["ForBatchMetaData", "批次划分", "analysis", 6],
  ["ForPlotRouteMap", "剧情路线图", "analysis", 5],
  ["GenDic", "术语表生成", "analysis", 3],
];

const opt = (name: string, description = "", extra: Partial<TranslatorOption> = {}): TranslatorOption => ({
  name,
  description,
  ...extra,
});

const API_LIST: TranslatorOption[] = API_ROWS.map(([name, label, group, order]) =>
  opt(name, `${name} 的后端描述`, { label, group, order })
);

const API_NAMES = API_LIST.map((t) => t.name);

describe("engineShortName / engineGroup（payload 派生 + 回退）", () => {
  it("有 label 时用后端短名与分组", () => {
    expect(engineShortName(API_LIST[0])).toBe("完整流水线");
    expect(engineShortName({ name: "ForToneCheck", label: "色彩检测" })).toBe("色彩检测");
    expect(engineGroup(API_LIST.find((t) => t.name === "ForFileMetaData")!)).toBe("analysis");
    expect(engineGroup({ group: "translate" })).toBe("translate");
  });

  it("label 缺失/空白回退引擎名，不抛错", () => {
    expect(engineShortName({ name: "ForFutureEngine" })).toBe("ForFutureEngine");
    expect(engineShortName({ name: "ForFutureEngine", label: "" })).toBe("ForFutureEngine");
    expect(engineShortName({ name: "ForFutureEngine", label: "   " })).toBe("ForFutureEngine");
  });

  it("group 缺失/未知归 other（旧后端载荷回退口径）", () => {
    expect(engineGroup({})).toBe("other");
    expect(engineGroup({ group: undefined })).toBe("other");
    expect(engineGroup({ group: "unknown-group" })).toBe("other");
  });
});

describe("engineHint / engineTitle（ENGINE_HINTS 为前端仅存本地表）", () => {
  it("已登记引擎用短说明，未登记回退后端描述", () => {
    expect(engineHint("ForToneCheck", "后端长描述")).toBe("标记用词色彩偏离基准的句子");
    expect(engineHint("ForFutureEngine", "后端长描述")).toBe("后端长描述");
    expect(engineHint("ForFutureEngine")).toBe("");
  });

  it("悬浮提示含引擎名，短说明与长描述不同时两者都给", () => {
    const title = engineTitle("ForToneCheck", "后端长描述");
    expect(title).toContain("ForToneCheck");
    expect(title).toContain("标记用词色彩偏离基准的句子");
    expect(title).toContain("后端长描述");
  });

  it("短说明与长描述相同时不重复展示", () => {
    const title = engineTitle("ForFutureEngine", "只有一段描述");
    expect(title.split("只有一段描述").length - 1).toBe(1);
  });
});

describe("filterEngines", () => {
  it("空查询与纯空白查询返回原列表（保持引用）", () => {
    expect(filterEngines(API_LIST, "")).toBe(API_LIST);
    expect(filterEngines(API_LIST, "   ")).toBe(API_LIST);
  });

  it("按引擎名匹配且大小写不敏感", () => {
    const got = filterEngines(API_LIST, "forgal-json");
    expect(got.map((t) => t.name)).toEqual(["ForGal-json-translate"]);
  });

  it("按后端下发的中文短名匹配", () => {
    const got = filterEngines(API_LIST, "残留");
    expect(got.map((t) => t.name)).toEqual(["ForJPResidue"]);
  });

  it("按短说明匹配（含关键词联想）", () => {
    const got = filterEngines(API_LIST, "色彩");
    expect(got.map((t) => t.name)).toEqual(["ForToneCheck", "ForToneCheckAgain"]);
  });

  it("空白分词为 AND 语义", () => {
    expect(filterEngines(API_LIST, "语义 复核").map((t) => t.name)).toEqual(["ForSemCheckAgain"]);
    expect(filterEngines(API_LIST, "语义 不存在的词")).toEqual([]);
  });

  it("未登记引擎（无 label）按后端描述匹配", () => {
    const list = [opt("ForFutureEngine", "未来某条路线分析用后端")];
    expect(filterEngines(list, "路线").map((t) => t.name)).toEqual(["ForFutureEngine"]);
  });

  it("无命中返回空数组", () => {
    expect(filterEngines(API_LIST, "zzz-不存在")).toEqual([]);
  });
});

describe("groupEngines（组序 + 组内按后端 order 排序）", () => {
  it("按 翻译执行 / 分析与元数据 / 后处理与校对 分组，空组不输出", () => {
    const groups = groupEngines(API_LIST);
    expect(groups.map((g) => g.id)).toEqual(["translate", "analysis", "postprocess"]);
    expect(groups.every((g) => g.items.length > 0)).toBe(true);
  });

  it("首个选项保持 ForGal-full-pipeline（与无选中时的默认值口径一致）", () => {
    const flat = flattenGroups(groupEngines(API_LIST));
    // 默认值来自 /api/translators 首项（ensureBackendSelection），此处锁定分组后首项与之一致
    expect(flat[0].name).toBe("ForGal-full-pipeline");
    expect(flat.length).toBe(API_LIST.length);
  });

  it("组内按后端 order 升序（下发顺序乱序时也按 order 归位）", () => {
    const groups = groupEngines(API_LIST);
    const analysis = groups.find((g) => g.id === "analysis")!;
    expect(analysis.items.map((t) => t.name)).toEqual([
      "ForGlobalPrompt",
      "ForRouteAnalysis",
      "ForGlobalAnalysis",
      "GenDic",
      "ForFileMetaData",
      "ForPlotRouteMap",
      "ForBatchMetaData",
    ]);
    const postprocess = groups.find((g) => g.id === "postprocess")!;
    expect(postprocess.items[0].name).toBe("ForImproveTranslation");
    expect(postprocess.items[1].name).toBe("ForFixRound");
  });

  it("缺 order 的引擎追加在所属组末尾，保持下发顺序", () => {
    const list = [
      opt("ForLaterEngine", "后注册的引擎", { label: "后注册", group: "postprocess" }),
      ...API_LIST,
    ];
    const groups = groupEngines(list);
    const postprocess = groups.find((g) => g.id === "postprocess")!;
    expect(postprocess.items[postprocess.items.length - 1].name).toBe("ForLaterEngine");
  });

  it("group 未知/缺失的引擎归入末尾的「其它」组", () => {
    const groups = groupEngines([
      ...API_LIST,
      opt("ForFutureEngine", "未来引擎"),
      opt("ForWeirdGroup", "未知分组", { group: "somerow" }),
    ]);
    expect(groups.map((g) => g.id)).toEqual(["translate", "analysis", "postprocess", "other"]);
    expect(groups[3].items.map((t) => t.name)).toEqual(["ForFutureEngine", "ForWeirdGroup"]);
    expect(groups[3].label).toBe("其它");
  });

  it("不修改入参数组的顺序", () => {
    const input = [...API_LIST];
    groupEngines(input);
    expect(input.map((t) => t.name)).toEqual(API_NAMES);
  });
});

describe("ENGINE_HINTS（前端仅存本地表）", () => {
  it("镜像 fixture 的每个引擎都有短说明（真实覆盖由根目录 py 测试锁定）", () => {
    for (const name of API_NAMES) {
      expect(ENGINE_HINTS[name], `${name} 缺少短说明`).toBeTruthy();
    }
  });
});
