import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { play, player, setPlayGuard, stop, toggle } from '../player';

const tick = () => new Promise((r) => setTimeout(r, 0));

describe('出声前的检查', () => {
  let plays = 0;
  beforeEach(() => {
    plays = 0;
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) { plays++; return Promise.resolve(); });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  });
  afterEach(() => { setPlayGuard(null); stop(); vi.restoreAllMocks(); });

  it('没设检查：同步出声（保住用户手势）', () => {
    play({ id: 'a', title: 'A', url: 'http://t/x' });
    expect(plays).toBe(1);
  });
  it('不放行：不出声，播放条显示原因', async () => {
    setPlayGuard(async () => '没检测到耳机');
    play({ id: 'b', title: 'B', url: 'http://t/y' });
    await tick();
    expect(plays).toBe(0);
    expect(player.value.error).toBe('没检测到耳机');
  });
  it('检查抛错 → 当不放行', async () => {
    setPlayGuard(async () => { throw new Error('boom'); });
    play({ id: 'c', title: 'C', url: 'http://t/z' });
    await tick();
    expect(plays).toBe(0);
    expect(player.value.error).toContain('boom');
  });
  it('放行：出声，清掉上次的原因；继续播（▶）也过检查', async () => {
    let ok = false;
    setPlayGuard(async () => (ok ? null : '没耳机'));
    play({ id: 'd', title: 'D', url: 'http://t/w' });
    await tick();
    expect(plays).toBe(0);
    ok = true;
    toggle();
    await tick();
    expect(plays).toBe(1);
    expect(player.value.error).toBe(null);
  });
});
