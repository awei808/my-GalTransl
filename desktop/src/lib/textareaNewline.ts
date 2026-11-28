/**
 * textareaNewline — 受控 textarea「Enter 插入换行」公用逻辑（纯函数，便于单测）。
 *
 * 背景（0.7.x 从 8 处内联实现抽出，此前散落在 wizard / 项目设置 / 提示词模板 /
 * 字典 / 校对页）：受控 textarea 里浏览器默认 Enter 换行会被随后的受控 value
 * 写回覆盖（换行丢失 / 光标错位），统一采用「preventDefault + 手动在光标处插入
 * \n + requestAnimationFrame 恢复光标」方案（等受控写回完成后再定位）。
 *
 * isComposing 防护：输入法组合中的 Enter 是确认候选词，不得当作换行插入。
 */

/** 在选区处插入换行的结果：新文本值与插入后的光标位置。 */
export type NewlineInsert = { value: string; caret: number };

/**
 * 纯函数：在 [selStart, selEnd) 选区处插入一个 "\n"（等效把选区替换为换行），
 * 返回新值与插入后的光标位置（selStart + 1，即换行符之后）。
 */
export function insertNewlineAtSelection(
  value: string,
  selStart: number,
  selEnd: number,
): NewlineInsert {
  return {
    value: value.slice(0, selStart) + "\n" + value.slice(selEnd),
    caret: selStart + 1,
  };
}

/**
 * 受控 textarea 的 onKeyDown 处理：Enter 在光标处插入换行并把新值交给 onChange
 * （与 onInput 同口径：调用方通常直接传 signal setter 或统一的值回调）。
 * 光标恢复走 requestAnimationFrame，等受控 value 写回 DOM 后再定位。
 * 非 Enter 键 / 输入法组合中（isComposing）直接放行，不消费事件。
 */
export function handleTextareaEnter(
  e: KeyboardEvent,
  onChange: (value: string) => void,
): void {
  if (e.key !== "Enter" || e.isComposing) return;
  e.preventDefault();
  const ta = e.currentTarget as HTMLTextAreaElement;
  const r = insertNewlineAtSelection(ta.value, ta.selectionStart, ta.selectionEnd);
  onChange(r.value);
  requestAnimationFrame(() => {
    ta.selectionStart = ta.selectionEnd = r.caret;
  });
}
