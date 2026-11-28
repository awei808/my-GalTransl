/**
 * MultilineTextarea 组件行为验证：受控多行 textarea 的公用形态。
 *
 * 覆盖：值回调口径（键入与 Enter 插入换行同回调）、输入法 isComposing 防护、
 * rest 属性透传（class / rows / placeholder / spellcheck / data-* / onFocus）、
 * ref 转发、受控值响应式写回。Enter 插入的纯逻辑口径见 textareaNewline.test.ts。
 */
import { describe, it, expect, vi } from "vitest";
import { render, fireEvent } from "@solidjs/testing-library";
import { createSignal } from "solid-js";
import { MultilineTextarea } from "../components/MultilineTextarea";

/** 构造挂在元素上的 keydown 事件（isComposing 需手动注入，jsdom 构造器不支持） */
function pressKey(el: HTMLElement, key: string, isComposing = false) {
  const e = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
  Object.defineProperty(e, "isComposing", { value: isComposing });
  el.dispatchEvent(e);
  return e;
}

describe("MultilineTextarea", () => {
  it("渲染受控值并透传 rest 属性", () => {
    render(() => (
      <MultilineTextarea
        class="my-ta"
        rows="4"
        placeholder="提示文案"
        spellcheck={false}
        data-index="7"
        value="初始值"
        onInput={() => {}}
      />
    ));
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    expect(ta).not.toBeNull();
    expect(ta.value).toBe("初始值");
    expect(ta.classList.contains("my-ta")).toBe(true);
    expect(ta.getAttribute("rows")).toBe("4");
    expect(ta.placeholder).toBe("提示文案");
    expect(ta.getAttribute("spellcheck")).toBe("false");
    expect(ta.dataset.index).toBe("7");
  });

  it("键入触发 onInput 值回调（与原生 input 同口径）", () => {
    const onInput = vi.fn();
    render(() => <MultilineTextarea value="" onInput={onInput} />);
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    fireEvent.input(ta, { target: { value: "输入后" } });
    expect(onInput).toHaveBeenCalledWith("输入后");
  });

  it("Enter 在光标处插入换行并走同一 onInput 回调", () => {
    const onInput = vi.fn();
    render(() => <MultilineTextarea value="abc" onInput={onInput} />);
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    ta.selectionStart = 1;
    ta.selectionEnd = 1;
    const e = pressKey(ta, "Enter");
    expect(e.defaultPrevented).toBe(true);
    expect(onInput).toHaveBeenCalledWith("a\nbc");
  });

  it("输入法组合中（isComposing）的 Enter 不插入换行", () => {
    const onInput = vi.fn();
    render(() => <MultilineTextarea value="abc" onInput={onInput} />);
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    const e = pressKey(ta, "Enter", true);
    expect(e.defaultPrevented).toBe(false);
    expect(onInput).not.toHaveBeenCalled();
  });

  it("非 Enter 键不拦截", () => {
    const onInput = vi.fn();
    render(() => <MultilineTextarea value="abc" onInput={onInput} />);
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    const e = pressKey(ta, "a");
    expect(e.defaultPrevented).toBe(false);
    expect(onInput).not.toHaveBeenCalled();
  });

  it("受控值响应式写回：外部信号变化同步到 DOM", () => {
    const [value, setValue] = createSignal("v1");
    render(() => <MultilineTextarea value={value()} onInput={() => {}} />);
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    expect(ta.value).toBe("v1");
    setValue("v2");
    expect(ta.value).toBe("v2");
  });

  it("ref 转发拿到真实 textarea 元素", () => {
    let captured: HTMLTextAreaElement | undefined;
    render(() => (
      <MultilineTextarea value="" onInput={() => {}} ref={(el) => (captured = el)} />
    ));
    expect(captured).toBeInstanceOf(HTMLTextAreaElement);
    expect(captured?.tagName).toBe("TEXTAREA");
  });

  it("onFocus/onBlur 透传", () => {
    const onFocus = vi.fn();
    const onBlur = vi.fn();
    render(() => (
      <MultilineTextarea value="" onInput={() => {}} onFocus={onFocus} onBlur={onBlur} />
    ));
    const ta = document.querySelector("textarea") as HTMLTextAreaElement;
    fireEvent.focus(ta);
    fireEvent.blur(ta);
    expect(onFocus).toHaveBeenCalledTimes(1);
    expect(onBlur).toHaveBeenCalledTimes(1);
  });
});
