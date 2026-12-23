import { afterEach, beforeEach, expect, test, vi } from 'vitest';

/* 解锁 cookie 的续期：图片带不了请求头，全靠它。过期了图片 404，页面其余部分照常。 */

const MIN = 60_000;
let hidden = false;
let unlocks = 0;
let ok = true;
let mod: typeof import('../token') | null = null;

function show(v: boolean) {
  hidden = !v;
  document.dispatchEvent(new Event('visibilitychange', { bubbles: true }));
}

async function start() {
  vi.resetModules();
  sessionStorage.setItem('myspiders-token-full', 't');
  sessionStorage.setItem('myspiders-active-at', String(Date.now()));
  const m = await import('../token');
  mod = m;
  await m.initToken();
  return m;
}

function brokenImg(src: string) {
  const img = document.createElement('img');
  img.setAttribute('src', src);
  document.body.append(img);
  const set = vi.spyOn(img, 'src', 'set');
  return { img, set, fail: () => img.dispatchEvent(new Event('error')) };
}

beforeEach(() => {
  vi.useFakeTimers();
  hidden = false; unlocks = 0; ok = true;
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/privacy/unlock') { unlocks++; return { ok, status: ok ? 200 : 502, json: async () => ({}) }; }
    return { ok: true, status: 200, json: async () => ({}) };
  }));
});
// 先上锁：上一个用例的模块实例还挂在 window 的监听上，不锁会跟着一起续
afterEach(async () => { await mod?.lock(); vi.useRealTimers(); vi.unstubAllGlobals(); sessionStorage.clear(); document.body.innerHTML = ''; });

test('在前台：约 4 分钟续一次', async () => {
  await start();
  expect(unlocks).toBe(1);
  await vi.advanceTimersByTimeAsync(9 * MIN);
  expect(unlocks).toBe(3);
});

test('在后台不续，切回来马上补续；刚续过就不重复', async () => {
  await start();
  show(false);
  await vi.advanceTimersByTimeAsync(12 * MIN);
  expect(unlocks).toBe(1);
  show(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(unlocks).toBe(2);
  show(false); show(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(unlocks).toBe(2);
});

test('续失败了不算续过，很快再试', async () => {
  await start();
  ok = false;
  await vi.advanceTimersByTimeAsync(4 * MIN + 20_000);
  const n = unlocks;
  ok = true;
  await vi.advanceTimersByTimeAsync(20_000);
  expect(unlocks).toBe(n + 1);
});

test('图片因为 cookie 过期没加载出来：续上后重载，只重载一次', async () => {
  await start();
  show(false);
  await vi.advanceTimersByTimeAsync(12 * MIN);
  hidden = false;                       // 还没来得及补续，图片先失败了
  const a = brokenImg('/api/x/1'), b = brokenImg('/api/x/2'), out = brokenImg('https://example.com/x.jpg');
  a.fail(); b.fail(); out.fail();
  await vi.advanceTimersByTimeAsync(0);
  expect(unlocks).toBe(2);              // 一起失败的只续一次
  expect(a.set).toHaveBeenCalledTimes(1);
  expect(b.set).toHaveBeenCalledTimes(1);
  expect(out.set).not.toHaveBeenCalled();
  a.fail();                             // 真的没有这张图：不死循环
  await vi.advanceTimersByTimeAsync(0);
  expect(a.set).toHaveBeenCalledTimes(1);
});
