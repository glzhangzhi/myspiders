import { signal } from '@preact/signals';
import type { ComponentType } from 'preact';

/**
 * 全局音频播放器（挂在外壳层，切页面不中断）。通用组件，不认识任何具体功能：
 * 功能页把一条「轨道」交给 `play()`，轨道自带取地址、存进度的回调。
 *
 * 约定（机主定的）：
 *  - 必须用 <audio> 元素（小米 HyperOS + Chrome 实测锁屏、切后台都能继续播），不做 PWA；
 *  - 接 Media Session：锁屏/通知栏显示标题作者，播放/暂停/快进快退；
 *  - 不做睡眠定时器；「下一条」由功能页决定：`setNext()` 交一个回调进来，听完自动调它、锁屏也出现「下一首」
 *    按钮；没交就听完停下。播放器自己不维护列表；
 *  - 进度每隔几秒和暂停时交给 `track.savePos` 存；听完报 `done = true`（位置记在结尾），
 *    下次从哪播由功能页决定（`startAt`）；
 *  - `track.syncPos`：继续播之前问一下功能页「别的设备是不是听到别处了」，回一个位置就先跳过去。
 *    播放/暂停状态从不跨设备同步（避免两台设备一起响）。
 */
export interface Track {
  id: string;
  title: string;
  artist?: string;
  album?: string;
  /** 播放地址（已准备好的文件）。 */
  url: string;
  /** 续播位置（秒）。 */
  startAt?: number;
  duration?: number;
  /** 播放条不显示时间数字，只留进度条。 */
  hideTime?: boolean;
  /** done = 听完了（pos 是结尾）。 */
  savePos?: (pos: number, done: boolean) => void | Promise<unknown>;
  /** 这条自己的「下一条」：有它就只认它，不用 `setNext` 交进来的（别的功能的队列不会接在它后面响）。 */
  next?: NextFn;
  /** 暂停后继续播之前调：回一个位置（秒）就先跳过去，回 null 照常继续。要快 —— 慢了也只等 2 秒。 */
  syncPos?: () => Promise<number | null>;
}

export interface PlayerState {
  track: Track | null;
  playing: boolean;
  pos: number;
  dur: number;
  loading: boolean;
  error: string | null;
}

/** 播放条右侧的附加按钮（功能页放进来，比如「播放队列」）。播放条不认识它是什么。 */
export const playerExtra = signal<ComponentType | null>(null);

/** 常驻：没有轨道时播放条也不收起（显示空闲态 + 附加按钮）。功能页进入时设 true、离开时设 false。 */
export const playerPinned = signal(false);

export const player = signal<PlayerState>({ track: null, playing: false, pos: 0, dur: 0, loading: false, error: null });

const SAVE_EVERY_MS = 5000;
const SKIP = { back: 15, fwd: 30 };

let audio: HTMLAudioElement | null = null;
let lastSaved = 0;

function set(p: Partial<PlayerState>) { player.value = { ...player.value, ...p }; }

function save(force = false) {
  const t = player.value.track;
  if (!t?.savePos || !audio) return;
  const now = Date.now();
  if (!force && now - lastSaved < SAVE_EVERY_MS) return;
  lastSaved = now;
  const pos = audio.currentTime;
  // 离结尾不到 3 秒就算听完：记 done（显示 100%），下次从头播由功能页决定
  const done = audio.ended || (audio.duration > 0 && audio.duration - pos < 3);
  Promise.resolve(t.savePos(done ? (Number.isFinite(audio.duration) ? audio.duration : pos) : pos, done)).catch(() => {});
}

// ── 下一条（功能页交进来；播放器不维护列表）──
/** user = 机主在页面上点的（空闲态的 ▶）：可以弹确认框；听完自动接、锁屏「下一首」都是 false（可能正锁屏）。 */
type NextFn = (o: { user: boolean }) => void;
let nextFn: NextFn | null = null;
/** 有没有「下一条」：空闲态的 ▶ 据此决定能不能点。 */
export const hasNext = signal(false);

/** 设置「下一条」回调：听完自动调、锁屏「下一首」按钮也调它。传 null 取消（听完就停）。 */
export function setNext(fn: NextFn | null) {
  nextFn = fn;
  hasNext.value = !!fn;
  syncNextButton();
}

function runNext(user: boolean) { (player.value.track?.next ?? nextFn)?.({ user }); }

function syncNextButton() {
  if (!('mediaSession' in navigator)) return;
  const on = !!(player.value.track?.next ?? nextFn);
  try { navigator.mediaSession.setActionHandler('nexttrack', on ? () => runNext(false) : null); } catch { /* 不支持 */ }
}

// ── 出声之前的检查（功能页交进来；播放器不认识具体规则，比如「只用耳机播」）──
/** 回 null = 放行；回一句话 = 不出声，这句话显示在播放条上。抛错、超时一律当不放行（宁可不响）。 */
type Guard = () => Promise<string | null>;
let guard: Guard | null = null;
const GUARD_TIMEOUT_MS = 3000;
const RECHECK_MS = 5000;
let lastRecheck = 0;

/** 设置出声前的检查：每次开播、继续播之前都问一次；播着的时候每隔几秒和设备变化时再问（耳机可能中途断开），不放行就暂停。 */
export function setPlayGuard(fn: Guard | null) { guard = fn; }

async function guardSays(): Promise<string | null> {
  if (!guard) return null;
  try {
    return await Promise.race([guard(), new Promise<string>((r) => setTimeout(() => r('检查输出设备超时，没播'), GUARD_TIMEOUT_MS))]);
  } catch (e) {
    return `检查输出设备失败，没播：${(e as Error)?.message ?? e}`;
  }
}

/** 先过检查再出声。没设检查时同步调 play()（保住用户手势：异步之后再 play() Safari 会拦）。 */
function startAudio(a: HTMLAudioElement, id: string): Promise<boolean> {
  const fail = (e: Error) => set({ loading: false, error: e.name === 'NotAllowedError' ? '浏览器拦住了自动播放，点一下 ▶' : e.message });
  if (!guard) { a.play().catch(fail); return Promise.resolve(true); }
  return guardSays().then((msg) => {
    if (player.value.track?.id !== id) return false;   // 检查期间换了轨道 / 关了
    if (msg) { a.pause(); set({ loading: false, playing: false, error: msg }); return false; }
    if (player.value.error) set({ error: null });
    a.play().catch(fail);
    return true;
  });
}

/** 播着的时候再问一次：不放行就暂停（比如蓝牙耳机断了、系统切回外放）。 */
function recheck(force = false) {
  const a = audio;
  if (!guard || !a || a.paused) return;
  const now = Date.now();
  if (!force && now - lastRecheck < RECHECK_MS) return;
  lastRecheck = now;
  // 播着时只认明确的「不放行」：检查超时、出错（锁屏后台时可能变慢）不打断正在听的
  void guard().then((msg) => { if (msg && !a.paused) { a.pause(); set({ error: msg }); } }).catch(() => {});
}

function el(): HTMLAudioElement {
  if (audio) return audio;
  const a = new Audio();
  a.preload = 'auto';
  a.addEventListener('timeupdate', () => { set({ pos: a.currentTime }); save(); updatePositionState(); recheck(); });
  a.addEventListener('playing', () => recheck(true));
  navigator.mediaDevices?.addEventListener?.('devicechange', () => recheck(true));
  a.addEventListener('durationchange', () => set({ dur: Number.isFinite(a.duration) ? a.duration : 0 }));
  a.addEventListener('play', () => { set({ playing: true }); setMs('playing'); });
  a.addEventListener('pause', () => { set({ playing: false }); setMs('paused'); save(true); });
  a.addEventListener('waiting', () => set({ loading: true }));
  a.addEventListener('canplay', () => set({ loading: false }));
  a.addEventListener('ended', () => { set({ playing: false }); save(true); runNext(false); });
  a.addEventListener('error', () => set({ loading: false, playing: false, error: '播放失败（文件可能已被清理，重新点一次会重新下载）' }));
  audio = a;
  installMediaSession();
  // 关页面 / 切走时尽量存一次
  window.addEventListener('pagehide', () => save(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) save(true); });
  return a;
}

function setMs(state: MediaSessionPlaybackState) {
  if ('mediaSession' in navigator) navigator.mediaSession.playbackState = state;
}

function updatePositionState() {
  if (!audio || !('mediaSession' in navigator) || !navigator.mediaSession.setPositionState) return;
  const d = audio.duration;
  if (!Number.isFinite(d) || d <= 0) return;
  try { navigator.mediaSession.setPositionState({ duration: d, position: Math.min(audio.currentTime, d), playbackRate: audio.playbackRate }); } catch { /* 部分浏览器在元数据未就绪时抛 */ }
}

function installMediaSession() {
  if (!('mediaSession' in navigator)) return;
  const ms = navigator.mediaSession;
  const h: [MediaSessionAction, MediaSessionActionHandler][] = [
    ['play', () => resume()],
    ['pause', () => audio?.pause()],
    ['seekbackward', (d) => seekBy(-(d.seekOffset || SKIP.back))],
    ['seekforward', (d) => seekBy(d.seekOffset || SKIP.fwd)],
    ['seekto', (d) => { if (d.seekTime !== undefined) seek(d.seekTime); }],
    ['stop', () => stop()],
  ];
  for (const [a, fn] of h) { try { ms.setActionHandler(a, fn); } catch { /* 不支持的 action */ } }
  // nexttrack 只在功能页交了「下一条」回调时注册（setNext）；previoustrack 不注册，系统用快退按钮代替
}

/** 轨道可以是 blob: 地址（功能页从本机存储取出来的）：换轨/关闭时释放，否则整段音频一直占着内存。 */
function releaseBlob(a: HTMLAudioElement) {
  if (a.src.startsWith('blob:')) URL.revokeObjectURL(a.src);
}

export function play(t: Track) {
  const a = el();
  const cur = player.value.track;
  if (cur && cur.id === t.id && a.src) { if (a.paused) void startAudio(a, t.id); return; }
  if (cur) save(true);
  set({ track: t, playing: false, pos: t.startAt ?? 0, dur: t.duration ?? 0, loading: true, error: null });
  syncNextButton();
  releaseBlob(a);
  a.src = t.url;
  const start = t.startAt ?? 0;
  if (start > 0) {
    const onMeta = () => { a.currentTime = Math.min(start, Math.max(0, (a.duration || start) - 1)); a.removeEventListener('loadedmetadata', onMeta); };
    a.addEventListener('loadedmetadata', onMeta);
  }
  if ('mediaSession' in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({ title: t.title, artist: t.artist ?? '', album: t.album ?? '' });
  }
  void startAudio(a, t.id);
}

/** 暂停后继续播（播放条 ▶、锁屏 ▶）：先过出声检查，再对一下别的设备的进度。 */
function resume() {
  const a = el();
  const t = player.value.track;
  if (!t || !a.paused) return;
  // play() 要在点击的同一个任务里调才算用户手势（Safari 很严）：所以先播、再在拿到进度后跳 ——
  // 最多响一两秒旧位置，换来任何浏览器都不被拦。设了出声检查时 play() 只能等检查完再调（Chrome 的手势是粘性的，不受影响）。
  void startAudio(a, t.id);
  if (!t.syncPos) return;
  const id = t.id;
  void Promise.race([t.syncPos(), new Promise<null>((r) => setTimeout(() => r(null), 2000))]).then((p) => {
    if (p !== null && player.value.track?.id === id && Math.abs(p - a.currentTime) > 5) seek(p);
  }).catch(() => {});
}

export function toggle() {
  const a = el();
  // 没有轨道（常驻的空闲态）：▶ = 播「下一条」（功能页决定是哪条，比如播放队列里第一条没听完的）
  if (!player.value.track) { runNext(true); return; }
  if (!a.paused) { a.pause(); return; }
  resume();
}

export function seek(sec: number) {
  if (!audio) return;
  const d = audio.duration;
  audio.currentTime = Math.max(0, Number.isFinite(d) ? Math.min(sec, d - 0.5) : sec);
  set({ pos: audio.currentTime });
  save(true);
}

export function seekBy(delta: number) { if (audio) seek(audio.currentTime + delta); }

export function stop() {
  if (!audio) return;
  save(true);
  audio.pause();
  releaseBlob(audio);
  audio.removeAttribute('src');
  audio.load();
  set({ track: null, playing: false, pos: 0, dur: 0, loading: false, error: null });
  if ('mediaSession' in navigator) { navigator.mediaSession.metadata = null; navigator.mediaSession.playbackState = 'none'; }
}

/** 正在播的这条标题/作者改了（比如刚编辑过）：同步到播放条与锁屏。 */
export function retitle(id: string, title: string, artist?: string) {
  const t = player.value.track;
  if (!t || t.id !== id) return;
  set({ track: { ...t, title, artist: artist ?? t.artist } });
  if ('mediaSession' in navigator && navigator.mediaSession.metadata) {
    navigator.mediaSession.metadata = new MediaMetadata({ title, artist: artist ?? t.artist ?? '', album: t.album ?? '' });
  }
}

export function fmtClock(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) sec = 0;
  const s = Math.floor(sec % 60), m = Math.floor((sec / 60) % 60), h = Math.floor(sec / 3600);
  const p = (n: number) => String(n).padStart(2, '0');
  return h ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}
