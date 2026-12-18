import { useEffect, useRef, useState } from 'preact/hooks';
import { applyTheme, themeMode } from '../lib/theme';
import { lockHotkey, watchActivity } from '../lib/token';
import { Skeleton } from '../ui';

/** 尚未迁移的旧页面：同源 iframe 嵌入，并把主题同步进去。 */
export function Embedded(p: { src: string; title: string }) {
  const ref = useRef<HTMLIFrameElement>(null);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => { setLoaded(false); }, [p.src]);
  useEffect(() => {
    const doc = ref.current?.contentDocument;
    if (doc && loaded) applyTheme(doc, themeMode.value);
  }, [themeMode.value, loaded]);
  return (
    <div style={{ position: 'relative', height: '100%' }}>
      {!loaded && <div style={{ position: 'absolute', inset: 0, padding: '22px' }}><Skeleton lines={6} h={18} /></div>}
      <iframe ref={ref} class="embed" src={p.src} title={p.title}
        style={{ visibility: loaded ? 'visible' : 'hidden' }}
        onLoad={() => {
          const doc = ref.current?.contentDocument;
          // in-shell：打开 theme.css 末尾那层玻璃质感（只在嵌入时生效，单独打开旧页面不变）
          if (doc) { doc.documentElement.classList.add('in-shell'); applyTheme(doc, themeMode.value); }
          // iframe 里的操作冒不到外壳：单独算进「有人在用」，Alt+L 上锁在里面也要能按
          const win = ref.current?.contentWindow;
          watchActivity(win);
          try { win?.addEventListener('keydown', lockHotkey); } catch { /* 跨源 */ }
          setLoaded(true);
        }} />
    </div>
  );
}
