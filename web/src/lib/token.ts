import { computed, signal } from '@preact/signals';

/* 两把令牌（见 app/core/privacy.py 的「隐私模式」）：
 *  - 设备令牌：localStorage，常驻。开了隐私模式时它是访客令牌（看不到隐藏的模块）；没开时就是管理员令牌。
 *  - 解锁令牌：sessionStorage，只活在这个标签页里（关掉即失效），30 分钟没操作自动上锁。
 * 请求带「解锁令牌 || 设备令牌」。旧页面在同源 iframe 里，读得到这两个键（common.js 的 getToken）。
 * 为什么常驻的是访客令牌：忘了上锁的后果应该是「看不到」，而不是「全露着」。
 *  - 设备钥匙：localStorage，常驻但平时不用。连点 Logo 10 下时拿它当解锁令牌（见 app/core/device_keys.py），
 *    省得每次输管理员令牌。在这台设备上输过一次管理员令牌时自动领。 */
export const TOKEN_KEY = 'myspiders-token';
export const FULL_KEY = 'myspiders-token-full';
export const DEVICE_KEY = 'myspiders-device-key';
const ACTIVE_KEY = 'myspiders-active-at';
export const IDLE_MS = 30 * 60_000;
const RENEW_MS = 4 * 60_000; // 解锁 cookie 10 分钟过期，4 分钟续一次

function ss(): Storage | null { try { return sessionStorage; } catch { return null; } }

export const deviceToken = signal<string>(localStorage.getItem(TOKEN_KEY) ?? '');
export const fullToken = signal<string>(ss()?.getItem(FULL_KEY) ?? '');
/** 请求实际带的令牌。 */
export const token = computed(() => fullToken.value || deviceToken.value);
/** 处于临时解锁状态（隐私模式开着、这个标签页输过管理员令牌）。 */
export const unlocked = computed(() => !!fullToken.value);
/** 解锁 cookie 已就位：<img>/<audio>/iframe/EventSource 带不了请求头，靠它。 */
export const cookieReady = signal(false);
/** 解锁状态已恢复（cookie 续上了）：外壳等它再渲染页面，免得 iframe / 图片抢在 cookie 之前加载。
 *  没解锁时一开始就是 true，不耽误首屏。 */
export const tokenReady = signal(!fullToken.peek());
/** 有接口回 401 时置真，外壳据此弹出令牌对话框。 */
export const tokenPrompt = signal(false);

/** 存设备钥匙（空串 = 删掉）。 */
export function setDeviceKey(v: string): void {
  if (v) localStorage.setItem(DEVICE_KEY, v);
  else localStorage.removeItem(DEVICE_KEY);
}

/** 给设备钥匙起个认得出的名字（工具箱里吊销时用）。 */
export function deviceLabel(ua = navigator.userAgent): string {
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android'
    : /Windows/.test(ua) ? 'Windows' : /Mac OS X|Macintosh/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : '设备';
  const br = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
    : /Safari\//.test(ua) ? 'Safari' : '浏览器';
  return `${os} · ${br}`;
}

/** 用管理员令牌给这台设备领一把钥匙（已有就不领）。失败不要紧：下次输令牌时再领。
 *  只在「刚输了管理员令牌」时自动领；在工具箱吊销了本设备之后不会悄悄又领回来。 */
export async function ensureDeviceKey(full: string): Promise<boolean> {
  if (localStorage.getItem(DEVICE_KEY)) return true;
  try {
    const r = await fetch('/api/privacy/devices', {
      method: 'POST', headers: { 'x-token': full, 'content-type': 'application/json' },
      body: JSON.stringify({ label: deviceLabel() }),
    });
    if (r.ok) { setDeviceKey(((await r.json()) as { key: string }).key); return true; }
  } catch { /* 离线 */ }
  return false;
}

/** 拿设备钥匙临时解锁。'none'：这台设备还没有钥匙；'revoked'：钥匙被吊销了（已删掉）。 */
export async function unlockWithDevice(): Promise<'unlocked' | 'none' | 'revoked'> {
  const k = localStorage.getItem(DEVICE_KEY) ?? '';
  if (!k) return 'none';
  const w = await whoami(k);
  if (!w.full) { setDeviceKey(''); return 'revoked'; }
  await unlock(k);
  return 'unlocked';
}

/** 存设备令牌（常驻）。 */
export function setToken(v: string): void {
  const t = v.trim();
  deviceToken.value = t;
  if (t) localStorage.setItem(TOKEN_KEY, t);
  else localStorage.removeItem(TOKEN_KEY);
}

// ── 解锁 / 上锁 ──

let idleTimer = 0;
let renewedAt = 0;
let renewing: Promise<void> | null = null;
let lastActive = Number(ss()?.getItem(ACTIVE_KEY) || 0) || Date.now();

async function renewCookie(): Promise<void> {
  const t = fullToken.peek();
  if (!t) return;
  try {
    const r = await fetch('/api/privacy/unlock', { method: 'POST', headers: { 'x-token': t } });
    if (r.status === 401) { void lockAndReload(); return; } // 管理员令牌换过了
    if (r.ok) { cookieReady.value = true; renewedAt = Date.now(); }
  } catch { /* 断网：下次再续 */ }
}

/** 离上次续成功满 4 分钟才续；正在续的那次大家一起等。 */
function renewIfDue(): Promise<void> {
  if (renewing) return renewing;
  if (!fullToken.peek() || Date.now() - renewedAt < RENEW_MS) return Promise.resolve();
  renewing = renewCookie().finally(() => { renewing = null; });
  return renewing;
}

const retried = new WeakMap<HTMLImageElement, string>();

/** 本站图片没加载出来，多半是 cookie 刚好过期（切回页面时图片可能抢在补续之前）：续上再载，同一地址只重来一次。 */
async function retryImage(e: Event): Promise<void> {
  const img = e.target;
  if (!(img instanceof HTMLImageElement) || !fullToken.peek()) return;
  const src = img.src;
  if (!src.startsWith(`${location.origin}/`) || retried.get(img) === src) return;
  await renewIfDue();
  if (Date.now() - renewedAt >= RENEW_MS || img.src !== src) return; // 没续上，或者已经换成别的图
  retried.set(img, src);
  img.src = src;
}

function touch() {
  lastActive = Date.now();
}

/** 「虽然没碰屏幕，但人在」：比如正在放音频。外壳把探针塞进来（token 不认识播放器）。 */
export const activityProbes: (() => boolean)[] = [];

function checkIdle() {
  if (!fullToken.peek()) return;
  if (activityProbes.some((f) => f())) touch();
  if (Date.now() - lastActive > IDLE_MS) { void lockAndReload(); return; }
  ss()?.setItem(ACTIVE_KEY, String(lastActive));
}

const ACTIVITY = ['pointerdown', 'keydown', 'wheel', 'touchstart', 'scroll'] as const;

/** 把一个窗口里的操作算作「有人在用」。旧页面在 iframe 里，事件冒不到外壳，要单独挂。 */
export function watchActivity(win: Window | null | undefined): void {
  if (!win) return;
  try { for (const ev of ACTIVITY) win.addEventListener(ev, touch, { passive: true, capture: true }); } catch { /* 跨源 */ }
}

/** 在后台不续（没人看就让 cookie 过期），所以切回来那一刻要马上补：固定每 4 分钟续、在后台就跳过的话，
 *  回来后最多有 4 分钟图片全是 404，而页面其余部分照常，看着像「没有封面」。 */
function tick() {
  checkIdle();
  if (!document.hidden) void renewIfDue();
}

function startTimers() {
  clearInterval(idleTimer);
  idleTimer = window.setInterval(tick, 20_000);
}

/** Alt+L：立刻上锁（只在解锁状态下有反应）。用 code 不用 key：Mac 上 Alt+L 打出来的是 ¬。 */
export function lockHotkey(e: KeyboardEvent): void {
  if (e.altKey && !e.ctrlKey && !e.metaKey && e.code === 'KeyL' && fullToken.peek()) { e.preventDefault(); void lockAndReload(); }
}

export async function unlock(full: string): Promise<void> {
  fullToken.value = full;
  ss()?.setItem(FULL_KEY, full);
  touch(); ss()?.setItem(ACTIVE_KEY, String(lastActive));
  startTimers();
  renewedAt = 0;
  await renewIfDue();
}

/** 上锁：丢掉这个标签页里的管理员令牌，删解锁 cookie。 */
export async function lock(): Promise<void> {
  clearInterval(idleTimer);
  fullToken.value = '';
  cookieReady.value = false;
  ss()?.removeItem(FULL_KEY);
  ss()?.removeItem(ACTIVE_KEY);
  try { await fetch('/api/privacy/lock', { method: 'POST', keepalive: true, signal: AbortSignal.timeout(3000) }); }
  catch { /* 删不掉：cookie 自己 10 分钟过期 */ }
}

/** 上锁并重载页面：导航、查询缓存、SSE、播放器、iframe 里的旧页面，一次全清干净。 */
export async function lockAndReload(): Promise<void> {
  await lock();
  location.replace('/dashboard');
}

export interface WhoAmI { valid: boolean; full: boolean; privacy: boolean }

export async function whoami(t: string): Promise<WhoAmI> {
  const r = await fetch('/api/privacy/whoami', { headers: { 'x-token': t } });
  if (!r.ok) return { valid: false, full: false, privacy: false };
  return r.json() as Promise<WhoAmI>;
}

async function fetchGuestToken(full: string): Promise<string | null> {
  const r = await fetch('/api/privacy/guest-token', { headers: { 'x-token': full } });
  return r.ok ? ((await r.json()) as { token: string }).token : null;
}

/** 令牌对话框里输进来的令牌：按种类存到该放的地方。返回结果给对话框提示用。 */
export async function acceptToken(v: string): Promise<'unlocked' | 'saved' | 'invalid'> {
  const t = v.trim();
  const w = await whoami(t);
  if (!w.valid) return 'invalid';
  if (w.full && w.privacy) {
    // 设备上常驻的一律换成访客令牌（新设备、刚清过、或存的是管理员令牌）：下次打开就是访客模式
    const g = await fetchGuestToken(t);
    if (g) setToken(g);
    await unlock(t);
    await ensureDeviceKey(t);
    return 'unlocked';
  }
  setToken(t);
  return 'saved';
}

/** 启动时：恢复解锁状态（续 cookie）；然后在后台检查老设备——localStorage 里存的是管理员令牌时，
 *  挪进 sessionStorage、换成访客令牌，重载一次让 iframe 等带上 cookie。 */
export async function initToken(): Promise<void> {
  window.addEventListener('visibilitychange', tick);
  window.addEventListener('error', (e) => { void retryImage(e); }, true); // 资源的 error 不冒泡，只能在捕获阶段接
  watchActivity(window);
  try {
    if (fullToken.peek()) {
      if (Date.now() - lastActive > IDLE_MS) await lock();
      else { startTimers(); await renewIfDue(); }
    }
  } finally { tokenReady.value = true; }
  const dev = deviceToken.peek();
  if (!dev || fullToken.peek()) return;
  try {
    const w = await whoami(dev);
    if (w.full && w.privacy) {
      const g = await fetchGuestToken(dev);
      if (g) { setToken(g); await unlock(dev); await ensureDeviceKey(dev); location.reload(); }
    }
  } catch { /* 离线：下次再迁 */ }
}

// ── 连点 Logo 解锁 ──

export const TAP_COUNT = 10;
const TAP_GAP_MS = 800;

/** 连点计数器：两次点击间隔超过 TAP_GAP_MS 就从头数。数满返回 true（并清零）。 */
export function makeTapCounter(n = TAP_COUNT, gap = TAP_GAP_MS): (now?: number) => boolean {
  let count = 0;
  let last = 0;
  return (now = Date.now()) => {
    count = now - last > gap ? 1 : count + 1;
    last = now;
    if (count < n) return false;
    count = 0;
    return true;
  };
}
