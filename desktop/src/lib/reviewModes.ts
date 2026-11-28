import type { MetadataType } from "./api/types";

// ── 打开文件 → 校对模式分类判定（纯函数，供 ReviewPage / SidebarPanel / 测试共用） ──
// 缓存目录分工（见 GalTransl/AGENTS.md）：
//   pass0_cache/route_analysis → {路线名}.json （路线分析分片，单对象）
//   pass0_cache → PlotRouteMap.json （剧情路线图）/ GlobalPrompt.json（全局提示词，单对象）
//   pass1_cache → *.meta.json       （per-file 文件级元数据）
//   pass2_cache → *.batch.json      （per-file 批次级元数据）
//   pass3_cache → *.txt.json        （翻译缓存，CacheEntry 数组）
export type ReviewMode = "translate" | "metadata" | "blocked";
export function modeInfoOf(path: string | null | undefined): {
  mode: ReviewMode;
  metaType: MetadataType;
  sourceFile: string;
} {
  if (!path) return { mode: "translate", metaType: "filemeta", sourceFile: "" };
  const norm = path.replace(/\\/g, "/");
  const base = norm.split("/").pop() ?? "";
  // 程序内部产物目录（与后端 _METADATA_REL_PREFIXES 同口径，GalTransl/server_cache.py）：
  //   gendic_cache → GenDic 断点分片 {mode}-b{n}.json（{schema,fingerprint,entries} 单对象）
  //   aftertrans_cache → 阶段 8 断点标记 {文件名}[.{group}].json（{fingerprint,finished_at} 单对象）
  //   fix_report → 修复报告 latest.json（dict 形状程序产物）
  // 均为 dict 形状单对象 JSON：按 CacheEntry 数组解析会在 snapshotKey 的 list.map 抛 TypeError，
  // 也不属于任何现有元数据编辑器（metaType 仅五种）——判 blocked，由加载分派 effect 拦截进入。
  // 用首段目录精确匹配而非 includes：防止 pass3 子目录重名（如 pass3_cache/sub/gendic_cache/x.json）误判
  const topDir = norm.split("/")[0];
  if (topDir === "gendic_cache" || topDir === "aftertrans_cache" || topDir === "fix_report") {
    return { mode: "blocked", metaType: "filemeta", sourceFile: "" };
  }
  // 路线分析分片：先于 pass0 通用判定，从 {路线名}.json 提取路线名
  if (norm.includes("pass0_cache/route_analysis/")) {
    const src = base.replace(/\.json$/, "");
    return { mode: "metadata", metaType: "routeanalysis", sourceFile: src };
  }
  if (norm.includes("pass0_cache/")) {
    // PlotRouteMap.json 为剧情路线图（mermaid 专用编辑器）；GlobalPrompt.json 仍走 globalprompt
    if (norm.endsWith("PlotRouteMap.json"))
      return { mode: "metadata", metaType: "plotroute", sourceFile: "" };
    return { mode: "metadata", metaType: "globalprompt", sourceFile: "" };
  }
  if (norm.includes("pass1_cache/")) {
    // 从 {filename}.meta.json 提取源文件名
    const src = base.replace(/\.meta\.json$/, "");
    return { mode: "metadata", metaType: "filemeta", sourceFile: src };
  }
  if (norm.includes("pass2_cache/")) {
    const src = base.replace(/\.batch\.json$/, "");
    return { mode: "metadata", metaType: "batchmeta", sourceFile: src };
  }
  return { mode: "translate", metaType: "filemeta", sourceFile: "" };
}
