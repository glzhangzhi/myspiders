import type { ComponentChildren, JSX } from 'preact';
import { glyph } from './icons';
import { useEffect, useRef } from 'preact/hooks';
import { useOutside } from '../lib/outside';

// 标题开头的 emoji（「💾 备份」）自动放进左边的图标方块；没有 emoji 的标题就不画方块。
const LEAD_ICON = /^(\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*)\s*(.*)$/su;

export function splitIcon(title: ComponentChildren): [string | null, ComponentChildren] {
  if (typeof title !== 'string') return [null, title];
  const m = LEAD_ICON.exec(title);
  return m && m[2] ? [m[1], m[2]] : [null, title];
}

/** 外层卡片：图标方块 + 标题（+ 一行说明）+ 右侧附注。内容里要再分一层就套 <Well>。 */
export { Icon, glyph } from './icons';

export function Card(p: { title?: ComponentChildren; icon?: ComponentChildren; desc?: ComponentChildren; sub?: ComponentChildren; children: ComponentChildren; class?: string; style?: JSX.CSSProperties }) {
  const [autoIcon, title] = splitIcon(p.title);
  const icon = glyph(p.icon ?? autoIcon, 17);
  return (
    <section class={`card ${p.class ?? ''}`} style={p.style}>
      {p.title && (
        <header class="card-head">
          {icon && <span class="card-icon" aria-hidden="true">{icon}</span>}
          <div class="card-title">
            <h3>{title}</h3>
            {p.desc && <div class="card-desc">{p.desc}</div>}
          </div>
          {p.sub && <div class="card-sub">{p.sub}</div>}
        </header>
      )}
      {p.children}
    </section>
  );
}

/** 卡片里的内槽：比外层再深（深色）或再亮（浅色）一级。label 是左上角的小标题，right 放在同一行右侧。 */
export function Well(p: { label?: ComponentChildren; right?: ComponentChildren; children: ComponentChildren; class?: string; style?: JSX.CSSProperties }) {
  return (
    <div class={`well ${p.class ?? ''}`} style={p.style}>
      {(p.label || p.right) && <div class="well-label"><span>{p.label}</span>{p.right && <span class="right">{p.right}</span>}</div>}
      {p.children}
    </div>
  );
}

/** 右上角的小胶囊，放计数或分值（「3 / 8」「13.8 分」）。 */
export function Pill(p: { tone?: 'dim' | 'red' | 'yellow' | 'green'; children: ComponentChildren; tip?: string }) {
  return <span class={`pill ${p.tone ?? ''}`} data-tip={p.tip}>{p.children}</span>;
}

/** 指标格：图标方块 + 小字标签 + 大号数字 + 小号单位（+ 一行附注）。放进 <div class="metrics"> 排成网格。 */
export function Metric(p: { icon?: ComponentChildren; label: ComponentChildren; value: ComponentChildren; unit?: ComponentChildren; sub?: ComponentChildren; color?: string; tip?: string }) {
  return (
    <div class="metric" data-tip={p.tip}>
      {p.icon && <span class="m-icon" aria-hidden="true">{glyph(p.icon, 15)}</span>}
      <div class="m-body">
        <span class="m-label">{p.label}</span>
        <span class="m-value" style={p.color ? { color: `var(--${p.color})` } : undefined}>{p.value}{p.unit && <span class="m-unit">{p.unit}</span>}</span>
        {p.sub && <span class="m-sub">{p.sub}</span>}
      </div>
    </div>
  );
}

/** 分段条：各段按 value 占比并排，下面一行图例。color 是主题变量名（不带 --）。 */
export function SegBar(p: { parts: { label: string; value: number; color: string; fmt?: string }[]; legend?: boolean }) {
  const parts = p.parts.filter((x) => x.value > 0);
  const total = parts.reduce((a, b) => a + b.value, 0) || 1;
  return (
    <div class="col" style={{ gap: '8px' }}>
      <div class="segbar">
        {parts.map((x) => <span key={x.label} data-tip={`${x.label}：${x.fmt ?? x.value}`} style={{ flex: `${x.value / total} 1 0`, background: `var(--${x.color})` }} />)}
      </div>
      {p.legend !== false && (
        <div class="legend">{parts.map((x) => <span key={x.label}><i style={{ background: `var(--${x.color})` }} />{x.label} {x.fmt ?? x.value}</span>)}</div>
      )}
    </div>
  );
}

export function Stat(p: { label: string; value: ComponentChildren; delta?: ComponentChildren; color?: string }) {
  return (
    <div class="stat">
      <span class="label">{p.label}</span>
      <span class="value" style={p.color ? { color: `var(--${p.color})` } : undefined}>{p.value}</span>
      {p.delta !== undefined && <span class="delta">{p.delta}</span>}
    </div>
  );
}

export function Bar(p: { pct: number; color?: string }) {
  const pct = Math.max(0, Math.min(100, p.pct));
  return <div class="bar"><span style={{ width: `${pct}%`, background: p.color ? `var(--${p.color})` : undefined }} /></div>;
}

export function Badge(p: { tone?: 'green' | 'red' | 'yellow' | 'blue' | 'accent'; children: ComponentChildren; title?: string }) {
  return <span class={`badge ${p.tone ?? ''}`} title={p.title}>{p.children}</span>;
}

export function Skeleton(p: { h?: number; w?: string; lines?: number }) {
  const n = p.lines ?? 1;
  return (
    <div class="col">
      {Array.from({ length: n }, (_, i) => (
        <div key={i} class="skeleton" style={{ height: `${p.h ?? 14}px`, width: i === n - 1 && n > 1 ? '60%' : p.w ?? '100%' }} />
      ))}
    </div>
  );
}

export function Empty(p: { children: ComponentChildren }) { return <div class="empty">{p.children}</div>; }
export function ErrorBox(p: { error: unknown }) {
  return <div class="error">{p.error instanceof Error ? p.error.message : String(p.error)}</div>;
}

/** 数据加载三态：加载中 → 骨架屏；出错 → 错误框；有数据 → render。 */
export function Async<T>(p: { q: { data?: T; error?: Error; loading: boolean }; lines?: number; children: (d: T) => ComponentChildren }) {
  if (p.q.data !== undefined) return <>{p.children(p.q.data)}</>;
  if (p.q.error) return <ErrorBox error={p.q.error} />;
  return <Skeleton lines={p.lines ?? 3} />;
}

export function Overlay(p: { onClose: () => void; children: ComponentChildren }) {
  const outside = useOutside(p.onClose);
  // 用 ref 拿最新的 onClose：effect 要等下一帧才重挂，刚打完字就按 Esc 会用到旧的，关掉时以为没改过、不保存
  const latest = useRef(p.onClose);
  latest.current = p.onClose;
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') latest.current(); };
    window.addEventListener('keydown', k);
    return () => window.removeEventListener('keydown', k);
  }, []);
  return <div class="overlay" {...outside}>{p.children}</div>;
}

export function Drawer(p: { title: ComponentChildren; onClose: () => void; actions?: ComponentChildren; children: ComponentChildren }) {
  return (
    <Overlay onClose={p.onClose}>
      <aside class="drawer" role="dialog" aria-label={typeof p.title === 'string' ? p.title : undefined}>
        <header><h2>{p.title}</h2>{p.actions}<button class="btn ghost sm" onClick={p.onClose} aria-label="关闭">✕</button></header>
        <div class="body">{p.children}</div>
      </aside>
    </Overlay>
  );
}

export function Switch(p: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean; label?: string }) {
  return <button type="button" role="switch" aria-checked={p.on} aria-label={p.label} class={`switch ${p.on ? 'on' : ''}`} disabled={p.disabled} onClick={() => p.onChange(!p.on)} />;
}

export function Tabs<T extends string>(p: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void }) {
  return (
    <div class="tabs" role="tablist">
      {p.options.map((o) => (
        <button key={o.value} role="tab" aria-selected={o.value === p.value} class={o.value === p.value ? 'on' : ''} onClick={() => p.onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  );
}

export interface Column<R> { key: string; label: string; num?: boolean; render?: (r: R) => ComponentChildren }
/** 表格；行数多时只渲染前 limit 行并提供「显示全部」。 */
export function Table<R extends Record<string, unknown>>(p: { rows: R[]; cols: Column<R>[]; limit?: number; rowKey?: (r: R, i: number) => string | number; showAll?: boolean; onShowAll?: () => void }) {
  const limit = p.limit ?? 200;
  const rows = p.showAll ? p.rows : p.rows.slice(0, limit);
  return (
    <div style={{ overflowX: 'auto' }}>
      <table class="table">
        <thead><tr>{p.cols.map((c) => <th key={c.key} class={c.num ? 'num' : ''}>{c.label}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={p.rowKey ? p.rowKey(r, i) : i}>
              {p.cols.map((c) => <td key={c.key} class={c.num ? 'num' : ''}>{c.render ? c.render(r) : String(r[c.key] ?? '—')}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      {!p.showAll && p.rows.length > limit && (
        <div class="row" style={{ justifyContent: 'center', padding: '8px' }}>
          <button class="btn sm" onClick={p.onShowAll}>显示全部 {p.rows.length} 行</button>
        </div>
      )}
    </div>
  );
}
