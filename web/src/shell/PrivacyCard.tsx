import { useEffect, useState } from 'preact/hooks';
import { api } from '../lib/api';
import { toast, toastError } from '../lib/toast';
import { Badge, Card, Skeleton, Switch } from '../ui';
import { privacyHidden } from './nav';
import { fmtDE } from '../lib/format';
import { DEVICE_KEY, ensureDeviceKey, fullToken, setDeviceKey } from '../lib/token';

interface Device { id: string; label: string; created_at: string; last_used_at: string }

/** 记住的设备：连点 Logo 10 下就能解锁的设备。设备丢了在这里吊销。 */
function Devices() {
  const [list, setList] = useState<Device[] | null>(null);
  const [cur, setCur] = useState<string | null>(null);
  const local = localStorage.getItem(DEVICE_KEY) ?? '';
  const load = () => api<{ devices: Device[]; current: string | null }>('/api/privacy/devices',
    { quiet: true, headers: local ? { 'x-device-key': local } : undefined })
    .then((r) => { setList(r.devices); setCur(r.current); }).catch(toastError);
  useEffect(() => { void load(); }, []);
  const revoke = async (d: Device) => {
    if (!confirm(`吊销「${d.label}」？那台设备之后要再输一次管理员令牌才能解锁。`)) return;
    try {
      await api(`/api/privacy/devices/${d.id}`, { method: 'DELETE' });
      if (d.id === cur) { setDeviceKey(''); toast('已吊销本设备的钥匙', 'ok'); location.replace('/dashboard'); return; }
      toast('已吊销', 'ok'); void load();
    } catch (x) { toastError(x); }
  };
  return (
    <div style={{ marginTop: 14 }}>
      <div class="small" style={{ fontWeight: 600, marginBottom: 6 }}>记住的设备 <span class="muted" style={{ fontWeight: 400 }}>· 连点 Logo 10 下解锁</span></div>
      {!list ? <Skeleton lines={2} /> : !list.length
        ? <div class="small muted">还没有。在一台设备上输一次管理员令牌，就会记住它。</div>
        : <div class="col" style={{ gap: '6px' }}>
            {list.map((d) => (
              <div key={d.id} class="row small" style={{ gap: '8px' }}>
                <span>{d.label}</span>
                {d.id === cur && <Badge tone="accent">本设备</Badge>}
                <span class="muted">最近 {fmtDE(d.last_used_at)}</span>
                <button class="btn sm danger" style={{ marginLeft: 'auto' }} onClick={() => void revoke(d)}>吊销</button>
              </div>
            ))}
          </div>}
      {list && !cur && (fullToken.value.startsWith('dk_')
        ? null
        : <div class="row small" style={{ marginTop: 8 }}>
            <span class="muted">本设备还没记住</span>
            <button class="btn sm" style={{ marginLeft: 'auto' }} onClick={async () => {
              setDeviceKey('');
              if (await ensureDeviceKey(fullToken.peek())) { toast('已记住本设备：以后连点 Logo 10 下解锁', 'ok'); void load(); }
              else toast('没记住（网络？）', 'err');
            }}>记住本设备</button>
          </div>)}
    </div>
  );
}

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
      {cfg.enabled && <Devices />}
    </Card>
  );
}
