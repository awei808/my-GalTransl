/**
 * MultilineTextarea — 受控多行 textarea，Enter 在光标处插入换行（公用组件）。
 *
 * 0.7.x 从 wizard / 项目设置 / 提示词模板 / 字典 / 校对页的 8 处重复实现抽出：
 * 受控 textarea 的浏览器默认 Enter 换行会被受控 value 写回覆盖，统一走
 * lib/textareaNewline.ts 的「preventDefault + 手动插入 + rAF 恢复光标」方案
 * （含输入法 isComposing 防护：组合中的 Enter 是确认候选词，不插入换行）。
 *
 * props.onInput 统一为值回调（与 Enter 插入同口径），其余 textarea 属性
 * （class / rows / placeholder / spellcheck / ref / data-* / onFocus 等）原样透传。
 * 换行展示口径与自适应高度不在本组件职责内（展示走 CSS pre-wrap，高度走 field-sizing）。
 */
import type { JSX } from "solid-js";
import { splitProps } from "solid-js";
import { handleTextareaEnter } from "../lib/textareaNewline";

type MultilineTextareaProps = Omit<
  JSX.TextareaHTMLAttributes<HTMLTextAreaElement>,
  "value" | "onInput" | "ref" | "onKeyDown"
> & {
  /** 受控值 */
  value: string;
  /** 值回调：用户键入与 Enter 插入换行共用同一回调（新值为插入换行后的完整文本） */
  onInput: (value: string) => void;
  /** ref 转发：挂载后拿到真实 textarea 元素 */
  ref?: (el: HTMLTextAreaElement) => void;
};

export function MultilineTextarea(props: MultilineTextareaProps) {
  // splitProps 保持 rest 的响应性；value/onInput/ref 由组件内接管
  const [own, rest] = splitProps(props, ["value", "onInput", "ref"]);
  return (
    <textarea
      {...rest}
      ref={(el) => own.ref?.(el)}
      value={own.value}
      onInput={(e) => own.onInput(e.currentTarget.value)}
      onKeyDown={(e) => handleTextareaEnter(e, own.onInput)}
    />
  );
}
