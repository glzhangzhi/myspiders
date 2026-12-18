import { useEffect, useState } from 'preact/hooks';
import { api } from '../lib/api';
import { toast, toastError } from '../lib/toast';
import { Badge, Card, Skeleton, Switch } from '../ui';
import { privacyHidden } from './nav';

interface Cfg { enabled: boolean; hidden: string[]; modules: { id: string; title: string; private: boolean; locked: boolean }[] }

/** 隐私模式：勾上的模块对访客令牌整个不存在（接口、旧页面、导航、任务都 404）。只在解锁时出现。 */
export function PrivacyCard() {
  const [cfg, setCfg] = useState<Cfg | null>(null);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api<Cfg>('/api/privacy', { quiet: true }).then((c) => { setCfg(c); setSel(new Set(c.hidden)); }).catch(toastError);
  }, []);
  if (!cfg) return <Card title="🙈 隐私模式"><Skeleton lines={3} /></Card>;
  const dirty = sel.size !== cfg.hidden.length || cfg.hidden.some((h) => !sel.has(h));
  const toggle = (id: string, on: boolean) => { const s = new Set(sel); if (on) s.add(id); else s.delete(id); setSel(s); };
  const save = async () => {
    setBusy(true);
    try {
      const r = await api<{ hidden: string[] }>('/api/privacy', { method: 'PUT', body: { hidden: [...sel] } });
      setCfg({ ...cfg, hidden: r.hidden });
      privacyHidden.value = new Set(r.hidden);
      toast(`已保存：访客看不到 ${r.hidden.length} 个模块`, 'ok');
    } catch (x) { toastError(x); } finally { setBusy(false); }
  };
  return (
    <Card title="🙈 隐私模式" desc="勾上的模块，用设备上的访客令牌时整个不存在（接口、页面、导航、任务都 404）"
      sub={!cfg.enabled ? <Badge tone="yellow" title="服务器 .env 里没配 GUEST_TOKEN">未启用</Badge> : undefined}>
      <div class="col" style={{ gap: '6px', maxHeight: '320px', overflowY: 'auto' }}>
        {cfg.modules.map((m) => (
          <div key={m.id} class="row small" style={{ gap: '8px', opacity: m.locked ? 0.5 : 1 }}>
            <Switch on={sel.has(m.id)} disabled={m.locked} label={`隐藏 ${m.title}`} onChange={(on) => toggle(m.id, on)} />
            <span>{m.title}</span><span class="muted mono">{m.id}</span>
            {m.private && <span class="muted">· 私有</span>}
          </div>
        ))}
      </div>
      <div class="row" style={{ marginTop: 10 }}>
        <span class="small muted">已选 {sel.size} 个</span>
        <button class="btn primary sm" style={{ marginLeft: 'auto' }} disabled={busy || !dirty} onClick={save}>保存</button>
      </div>
    </Card>
  );
}
