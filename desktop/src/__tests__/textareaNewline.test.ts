/**
 * textareaNewline 单测：受控 textarea「Enter 插入换行」公用逻辑。
 *
 * 回归背景：0.7.x 前该逻辑在 wizard / 项目设置 / 提示词模板 / 字典 / 校对页
 * 各自内联实现共 8 处（其中 5 处缺输入法 isComposing 防护），现统一收敛到
 * lib/textareaNewline.ts，行为口径由本文件锁定。
 */
import { describe, it, expect, vi } from "vitest";
import {
  insertNewlineAtSelection,
  handleTextareaEnter,
} from "../lib/textareaNewline";

describe("insertNewlineAtSelection", () => {
  it("光标在中间时插入换行并返回新光标位置", () => {
    expect(insertNewlineAtSelection("abc", 1, 1)).toEqual({ value: "a\nbc", caret: 2 });
  });

  it("光标在开头/结尾时也能插入", () => {
    expect(insertNewlineAtSelection("abc", 0, 0)).toEqual({ value: "\nabc", caret: 1 });
    expect(insertNewlineAtSelection("abc", 3, 3)).toEqual({ value: "abc\n", caret: 4 });
  });

  it("有选区时把选区替换为换行", () => {
    expect(insertNewlineAtSelection("abcdef", 1, 4)).toEqual({ value: "a\nef", caret: 2 });
  });

  it("空文本插入换行", () => {
    expect(insertNewlineAtSelection("", 0, 0)).toEqual({ value: "\n", caret: 1 });
  });
});

describe("handleTextareaEnter", () => {
  /**
   * 构造传给 handleTextareaEnter 的 keydown 事件。
   * 不经 dispatchEvent（分发结束后 currentTarget 归 null），
   * 直接注入 currentTarget，模拟 onKeyDown 处理器在分发中收到的事件。
   */
  function makeEvent(ta: HTMLTextAreaElement, init: { key: string; isComposing?: boolean }) {
    const e = new KeyboardEvent("keydown", { key: init.key, cancelable: true });
    Object.defineProperty(e, "isComposing", { value: init.isComposing ?? false });
    Object.defineProperty(e, "currentTarget", { value: ta });
    return e;
  }

  function makeTextarea(value: string, selStart: number, selEnd: number) {
    const ta = document.createElement("textarea");
    ta.value = value;
    ta.selectionStart = selStart;
    ta.selectionEnd = selEnd;
    return ta;
  }

  it("Enter：preventDefault 并把插入换行后的新值交给 onChange", () => {
    const ta = makeTextarea("abc", 1, 1);
    const onChange = vi.fn();
    const e = makeEvent(ta, { key: "Enter" });
    handleTextareaEnter(e, onChange);
    expect(e.defaultPrevented).toBe(true);
    expect(onChange).toHaveBeenCalledWith("a\nbc");
  });

  it("Enter 有选区：选区被替换为换行", () => {
    const ta = makeTextarea("abcdef", 1, 4);
    const onChange = vi.fn();
    handleTextareaEnter(makeEvent(ta, { key: "Enter" }), onChange);
    expect(onChange).toHaveBeenCalledWith("a\nef");
  });

  it("非 Enter 键不消费事件、不回调", () => {
    const ta = makeTextarea("abc", 1, 1);
    const onChange = vi.fn();
    const e = makeEvent(ta, { key: "a" });
    handleTextareaEnter(e, onChange);
    expect(e.defaultPrevented).toBe(false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("输入法组合中（isComposing）的 Enter 不消费事件、不回调", () => {
    // 输入法组合中的 Enter 是确认候选词，不得插入换行
    const ta = makeTextarea("abc", 1, 1);
    const onChange = vi.fn();
    const e = makeEvent(ta, { key: "Enter", isComposing: true });
    handleTextareaEnter(e, onChange);
    expect(e.defaultPrevented).toBe(false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("光标恢复走 requestAnimationFrame（等受控写回后再定位）", () => {
    vi.useFakeTimers();
    try {
      const ta = makeTextarea("abc", 1, 1);
      handleTextareaEnter(makeEvent(ta, { key: "Enter" }), (v) => {
        // 模拟受控 value 写回：写回后选区被浏览器重置到末尾
        ta.value = v;
        ta.selectionStart = ta.selectionEnd = ta.value.length;
      });
      vi.runAllTimers();
      expect(ta.selectionStart).toBe(2);
      expect(ta.selectionEnd).toBe(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
