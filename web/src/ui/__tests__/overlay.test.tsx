import { render } from 'preact';
import { expect, test, vi } from 'vitest';
import { Overlay } from '..';

const fire = (el: Element, ...types: string[]) => types.forEach((t) => el.dispatchEvent(new MouseEvent(t, { bubbles: true })));

test('点外面才关；从里面拖到外面、从外面拖进来都不关', () => {
  const close = vi.fn(), root = document.createElement('div');
  document.body.appendChild(root);
  render(<Overlay onClose={close}><input /></Overlay>, root);
  const mask = root.querySelector('.overlay')!, input = root.querySelector('input')!;
  fire(input, 'mousedown'); fire(mask, 'mouseup', 'click');      // 浏览器把 click 派给共同祖先
  fire(mask, 'mousedown'); fire(input, 'mouseup'); fire(mask, 'click');
  fire(input, 'mousedown', 'mouseup', 'click');
  expect(close).not.toHaveBeenCalled();
  fire(mask, 'mousedown', 'mouseup', 'click');
  expect(close).toHaveBeenCalledTimes(1);
});

test('重渲染后马上按 Esc，用的是新的 onClose', async () => {
  const old = vi.fn(), now = vi.fn(), root = document.createElement('div');
  render(<Overlay onClose={old}>x</Overlay>, root);
  await new Promise((r) => setTimeout(r, 120));       // 等 effect 挂上
  render(<Overlay onClose={now}>x</Overlay>, root);
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
  expect(old).not.toHaveBeenCalled();
  expect(now).toHaveBeenCalledTimes(1);
  render(null, root);
});
