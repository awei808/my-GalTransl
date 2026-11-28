/**
 * engineDisplay — 翻译后端（引擎）在选择器中的展示派生逻辑。
 *
 * 值的口径不变：选项 value 始终是引擎名（`/api/translators` 返回的 name），
 * 提交任务与模型检测不受展示信息影响。
 *
 * 展示元数据的唯一真源在后端 `GalTransl/__init__.py` 的 TRANSLATOR_SUPPORTED，
 * 经 `/api/translators` 下发 `label`（中文短名）/`group`（分组）/`order`（组内顺序），
 * 本模块只做派生（分组渲染/过滤/未收录回退）：短名回退引擎名、说明回退后端长描述、
 * 分组归「其它」，旧后端或缓存载荷缺字段时不崩。
 * 本文件仅保留两块前端本地数据：
 * - ENGINE_GROUP_LABELS / ENGINE_GROUP_ORDER：四个分组的显示名与先后（纯 UI 概念）；
 * - ENGINE_HINTS：单行短说明（约 26 个汉字内，超出由 CSS 省略号收尾）。
 * 新增引擎时只需在后端补元数据；ENGINE_HINTS 未补条目时回退长描述（仍可用）。
 */
import type { TranslatorOption } from "./api/types";

export type EngineGroupId = "translate" | "analysis" | "postprocess" | "other";

/** 分组显示名（组的先后顺序即 ENGINE_GROUP_ORDER） */
export const ENGINE_GROUP_LABELS: Record<EngineGroupId, string> = {
  translate: "翻译执行",
  analysis: "分析与元数据",
  postprocess: "后处理与校对",
  other: "其它",
};

export const ENGINE_GROUP_ORDER: EngineGroupId[] = [
  "translate",
  "analysis",
  "postprocess",
  "other",
];

/**
 * 单行短说明：宽度只够一行，控制在约 26 个汉字内，超出由 CSS 省略号收尾，
 * 完整描述与补充细节走 title 悬浮（见 engineTitle）。
 */
export const ENGINE_HINTS: Record<string, string> = {
  "ForGal-full-pipeline": "一键跑完全流程（不建议日常启用）",
  "ForGal-json-translate": "按批次翻译原文，建议最后执行本后端",
  ForGlobalPrompt: "AI 通读全文，生成世界观与角色档案",
  ForRouteAnalysis: "按剧情路线逐条做局部游戏分析",
  ForGlobalAnalysis: "把各路线分析汇总为全局游戏分析",
  GenDic: "AI 自动生成 gpt 字典",
  ForFileMetaData: "AI 分析每个文件的剧情与角色",
  ForPlotRouteMap: "由文件元数据生成剧情路线图",
  ForBatchMetaData: "按剧情划分批次，生成指导语言风格",
  ForImproveTranslation: "为可改进的句子给出备选译文",
  ForFixRound: "按所选问题类型组合修复译文",
  ForBRStation: "为换行位置异常的句子生成备选译文",
  ForJPResidue: "为残留日文的句子生成备选译文",
  ForBanWordFix: "为用词不当的句子生成备选译文",
  ForSemCheck: "标记语义差异过大的疑似错误句",
  ForSemCheckAgain: "复核疑似错误标记，剔除误报",
  ForToneCheck: "标记用词色彩偏离基准的句子",
  ForToneCheckAgain: "复核色彩不一致标记，剔除误报",
  ForVerboseCheck: "标记同源二译、无源增补的冗长句",
  ForVerboseCheckAgain: "复核节奏冗长标记，剔除误报",
  ForFluencyCheck: "标记翻译腔等中文不通顺句并给替换建议",
  ForFluencyCheckAgain: "复核中文不顺标记，剔除误报",
};

/** 中文短名：后端 label 优先（trim 后非空才采用），缺失/空白回退引擎名 */
export function engineShortName(t: Pick<TranslatorOption, "name" | "label">): string {
  const label = (t.label ?? "").trim();
  return label || t.name;
}

/** 单行短说明；未登记回退后端长描述（可见部分由 CSS 省略，完整内容在 title） */
export function engineHint(name: string, description = ""): string {
  return ENGINE_HINTS[name] ?? description;
}

/**
 * 悬浮提示：短说明 + 后端长描述（两者相同时不重复），并始终带上引擎名，
 * 便于用户与日志、首页任务列表里的引擎名对上号。
 */
export function engineTitle(name: string, description = ""): string {
  const hint = engineHint(name, description);
  return [name, hint === description ? "" : hint, description].filter(Boolean).join("\n");
}

/** 引擎所属分组：group 缺失或非已知标识（旧后端/未知分组）归 other */
export function engineGroup(t: Pick<TranslatorOption, "group">): EngineGroupId {
  const group = t.group;
  if (group === "translate" || group === "analysis" || group === "postprocess" || group === "other") {
    return group;
  }
  return "other";
}

/**
 * 查询过滤：空白分词后为 AND 语义，每个词需命中 引擎名 / 中文短名 / 短说明 / 后端描述
 * 之一；空查询返回原列表。不改变原数组。
 */
export function filterEngines(list: TranslatorOption[], query: string): TranslatorOption[] {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return list;
  return list.filter((t) => {
    const haystack = [
      t.name,
      t.label ?? "",
      engineHint(t.name, t.description),
      t.description,
    ]
      .join("\n")
      .toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}

export type EngineGroup = {
  id: EngineGroupId;
  label: string;
  items: TranslatorOption[];
};

/**
 * 分组 + 组内排序，供下拉直接渲染。
 * 组内按后端下发的 order 升序；缺 order 的追加在所属组末尾，保持下发顺序。
 * 只输出非空分组；group 缺失/未知的引擎归入末尾的「其它」组。
 */
export function groupEngines(list: TranslatorOption[]): EngineGroup[] {
  const apiIndex = new Map(list.map((t, i) => [t.name, i]));
  const buckets = new Map<EngineGroupId, TranslatorOption[]>();
  for (const id of ENGINE_GROUP_ORDER) buckets.set(id, []);
  for (const t of list) buckets.get(engineGroup(t))!.push(t);

  const groups: EngineGroup[] = [];
  for (const id of ENGINE_GROUP_ORDER) {
    const items = buckets.get(id)!;
    if (items.length === 0) continue;
    const rank = (t: TranslatorOption) => {
      const order = t.order;
      return typeof order === "number" && Number.isFinite(order) ? order : Number.MAX_SAFE_INTEGER;
    };
    items.sort(
      (a, b) =>
        rank(a) - rank(b) || (apiIndex.get(a.name) ?? 0) - (apiIndex.get(b.name) ?? 0)
    );
    groups.push({ id, label: ENGINE_GROUP_LABELS[id], items });
  }
  return groups;
}

/** 分组结果摊平为渲染顺序的一维列表（键盘上下移动与过滤结果定位共用同一口径） */
export function flattenGroups(groups: EngineGroup[]): TranslatorOption[] {
  return groups.flatMap((g) => g.items);
}
