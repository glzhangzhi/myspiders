import { useEffect, useState } from 'preact/hooks';
import { ErrorBoundary, lazy, LocationProvider, Route, Router, useLocation } from 'preact-iso';
import { ClaudeUsagePage } from './pages/ClaudeUsage';
import { Embedded } from './pages/Embedded';
import { NintendoPage } from './pages/Nintendo';
import { QimenPage } from './pages/Qimen';
import { SystemPage } from './pages/System';
import { legacyHashRoute, loadNav, loadPrivacyHidden, moduleErrors, navById, navLoaded, privacyHidden } from './shell/nav';
import { Palette } from './shell/Palette';
import { clickPageChip, listenPageChips, pageChips } from './shell/pageChips';
import { mobileOpen, Sidebar } from './shell/Sidebar';
import { loadSpiders, SpidersDrawer, useSpiderStream } from './shell/spiders';
import { TokenDialog } from './shell/TokenDialog';
import { Toolbox } from './shell/Toolbox';
import { PlayerBar } from './player/PlayerBar';
import { player } from './player/player';
import { activityProbes, initToken, lockHotkey, tokenReady, unlocked } from './lib/token';
import { loadPersisted, savePersisted } from './lib/persist';
import { toastError, toasts } from './lib/toast';
import { Empty, Skeleton } from './ui';

// 入籍考试页体积较大、只在手机刷题时打开：按需加载，不进首屏包
const LidPage = lazy(() => import('./pages/Lid').then((m) => m.LidPage));
// 机票面板同理：偶尔才用，按需加载
const FlightsPage = lazy(() => import('./pages/Flights').then((m) => m.FlightsPage));

// 私有原生页面（web/src/private/<id>/index.tsx，导出 `Page`）：公开仓库没有这个目录，
// glob 结果为空也照常构建 —— 所以这里不许静态 import 私有路径。按需加载，不进首屏包。
const PRIVATE_PAGES = Object.fromEntries(
  Object.entries(import.meta.glob<{ Page: () => preact.JSX.Element }>('./private/*/index.tsx'))
    .map(([path, load]) => [path.split('/')[2], lazy(() => load().then((m) => m.Page))]),
);

// 不带外壳的挂件页（web/src/private/<id>/widget.tsx，导出 `Widget`）：/dashboard/widget/<id>，给桌面挂件
// （DshTray）里的第二个 WebView 用。同样只走 glob，公开仓库里没有就是空的。
const WIDGETS = Object.fromEntries(
  Object.entries(import.meta.glob<{ Widget: () => preact.JSX.Element }>('./private/*/widget.tsx'))
    .map(([path, load]) => [path.split('/')[2], lazy(() => load().then((m) => m.Widget))]),
);

const NATIVE_PAGES: Record<string, () => preact.JSX.Element> = {
  health: SystemPage, nintendo: NintendoPage, qimen: QimenPage, claude_usage: ClaudeUsagePage, lid: LidPage, flights: FlightsPage,
  ...PRIVATE_PAGES,
};
const DEFAULT = 'health';

// 只认导航里有的页面：隐私模式下访客的导航里没有隐藏模块，直接敲 URL 也打不开它的原生页
const known = (id: string) => { const it = navById.value.get(id); return !!it && (!!NATIVE_PAGES[id] || !!it.legacy_url); };

function Page(p: { params?: { id?: string } }) {
  const id = p.params?.id || DEFAULT;
  const item = navById.value.get(id);
  const Native = NATIVE_PAGES[id];
  useEffect(() => { document.title = `${item?.title ?? 'MySpiders'} · MySpiders`; }, [item]);
  // 记住最后打开的页面：下次直接打开 /dashboard 时回到这里（只记存在的页面）
  // 只记 URL 里明写的 id：光秃秃的 /dashboard 也渲染默认页，而子组件 effect 先于外壳的跳转 effect 执行，
  // 这时记下默认页会把「上次的页面」冲掉，跳转永远不发生。
  const explicit = p.params?.id;
  // 隐藏模块的页面不记：上锁后 localStorage 里不该留着它的名字
  useEffect(() => {
    if (explicit && known(explicit) && !privacyHidden.value.has(item?.module ?? '')) savePersisted('lastPage', explicit);
  }, [explicit, navLoaded.value, privacyHidden.value]);
  // 解锁状态还没恢复（cookie 没续上）时先别渲染：iframe、图片会抢在 cookie 之前请求，被当成访客
  if (!tokenReady.value) return <div class="page"><Skeleton lines={6} h={18} /></div>;
  if (Native && id === DEFAULT) return <Native />;
  if (!navLoaded.value) return <div class="page"><Skeleton lines={6} h={18} /></div>;
  if (Native && item) return <Native />;
  if (item?.legacy_url) return <Embedded src={item.legacy_url} title={item.title} />;
  return <div class="page"><Empty>没有这个页面：{id}</Empty></div>;
}

function Topbar() {
  const loc = useLocation();
  const id = loc.path.replace(/^\/dashboard\/?/, '').split('/')[0] || DEFAULT;
  const item = navById.value.get(id);
  return (
    <header class="topbar">
      <button class="btn ghost sm show-mobile" onClick={() => (mobileOpen.value = true)} aria-label="打开导航">☰</button>
      <h1>{item?.title ?? '系统'}</h1>
      {(pageChips.value[id] ?? []).map((c) => (
        <button key={c.id} class={`page-chip ${c.tone}`} title={c.title} onClick={() => clickPageChip(id, c.id)}>{c.label}</button>
      ))}
      <span class="spacer" />
      {moduleErrors.value.length > 0 && <span class="badge red" title={moduleErrors.value.map((m) => `${m.id}: ${m.error}`).join('\n')}>{moduleErrors.value.length} 个模块加载失败</span>}
    </header>
  );
}

function Shell() {
  const loc = useLocation();
  const [overlay, setOverlay] = useState<null | 'spiders' | 'tools' | 'palette'>(null);
  const conn = useSpiderStream();

  useEffect(() => {
    void initToken();
    loadNav().catch(toastError);
    // 正在放音频也算「有人在用」，不自动上锁
    activityProbes.push(() => player.peek().playing);
    const offChips = listenPageChips();
    loadSpiders().catch(() => {});
    // 旧面板的 hash 书签（/dashboard#mercor）
    const r = legacyHashRoute(location.hash);
    if (r) { history.replaceState(null, '', r); loc.route(r, true); }
    const k = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setOverlay((o) => (o === 'palette' ? null : 'palette')); }
      lockHotkey(e);
    };
    window.addEventListener('keydown', k);
    return () => { window.removeEventListener('keydown', k); offChips(); };
  }, []);

  // 光秃秃的 /dashboard（书签、主屏图标）→ 回到上次打开的页面。旧面板 hash 书签优先（上面已处理）。
  // 原生页立刻跳；旧页面要等导航清单到了才知道它还在不在。
  useEffect(() => {
    if (!/^\/(dashboard\/?)?$/.test(loc.path) || location.hash) return;
    const last = loadPersisted('lastPage', '');
    if (last && last !== DEFAULT && navLoaded.value && known(last)) loc.route(`/dashboard/${last}`, true);
  }, [navLoaded.value]);

  useEffect(() => { if (unlocked.value) void loadPrivacyHidden(); }, [unlocked.value]);

  const close = () => setOverlay(null);
  return (
    <div class="app">
      <Sidebar onSpiders={() => setOverlay('spiders')} onTools={() => setOverlay('tools')} onPalette={() => setOverlay('palette')} />
      <div class="main">
        <Topbar />
        <main class="content">
          <Router>
            <Route path="/dashboard" component={Page} />
            <Route path="/dashboard/:id" component={Page} />
            <Route default component={Page} />
          </Router>
        </main>
        <PlayerBar />
      </div>
      {overlay === 'spiders' && <SpidersDrawer onClose={close} conn={conn} />}
      {overlay === 'tools' && <Toolbox onClose={close} />}
      {overlay === 'palette' && <Palette onClose={close} onSpiders={() => setOverlay('spiders')} onTools={() => setOverlay('tools')} />}
      <TokenDialog />
      <div class="toasts" aria-live="polite">{toasts.value.map((t) => <div key={t.id} class={`toast ${t.kind}`}>{t.text}</div>)}</div>
    </div>
  );
}

export function App() {
  const w = /^\/dashboard\/widget\/([\w-]+)/.exec(location.pathname)?.[1];
  const Widget = w ? WIDGETS[w] : undefined;
  if (Widget) return <LocationProvider><ErrorBoundary><Widget /></ErrorBoundary></LocationProvider>;
  return <LocationProvider><Shell /></LocationProvider>;
}
