import { useRef } from 'preact/hooks';

/** 「点外面关闭」：按下和松开都在遮罩上才算。
 *
 * 只看 click 不行：在输入框里拖选文字、松手时鼠标划到了外面，浏览器会把 click 派给两者的共同祖先，也就是遮罩。
 * 旧页面的同一条规则在 app/dashboard/common.js（initMaskGuard）。 */
export function useOutside(onClose: () => void) {
  const down = useRef(false), up = useRef(false);
  const on = (e: Event) => e.target === e.currentTarget;
  return {
    onMouseDown: (e: Event) => { down.current = on(e); up.current = false; },
    onMouseUp: (e: Event) => { up.current = on(e); },
    onClick: (e: Event) => {
      const ok = on(e) && down.current && up.current;
      down.current = up.current = false;
      if (ok) onClose();
    },
  };
}
