import { useState } from 'preact/hooks';
import { Overlay } from '../ui';
import { acceptToken, deviceToken, lockAndReload, setToken, tokenPrompt, unlocked } from '../lib/token';
import { toast } from '../lib/toast';

/** 输令牌：管理员令牌在开了隐私模式时只在本标签页临时解锁；其余令牌存在本设备。 */
export function TokenDialog() {
  const [v, setV] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  if (!tokenPrompt.value) return null;
  const close = () => { tokenPrompt.value = false; setErr(''); };
  const save = async (e: Event) => {
    e.preventDefault();
    setBusy(true); setErr('');
    try {
      const r = await acceptToken(v);
      if (r === 'invalid') { setErr('令牌无效'); return; }
      setV(''); close();
      if (r === 'unlocked') {
        // 重载：导航、页面、旧页面 iframe 都按完整权限重新加载
        location.reload();
        return;
      }
      toast('令牌已保存', 'ok');
    } catch { setErr('验证失败（网络？）'); }
    finally { setBusy(false); }
  };
  return (
    <Overlay onClose={close}>
      <form class="dialog" onSubmit={save}>
        <h2>🔑 {unlocked.value ? '管理令牌' : '令牌 / 解锁'}</h2>
        <p class="muted small" style={{ marginTop: 0 }}>
          写操作与私密接口需要令牌（请求头 x-token）。开了隐私模式时，管理员令牌只在本标签页生效，
          关掉标签页或 30 分钟没操作就自动上锁（<kbd>Alt L</kbd> 立刻上锁）。
          输过一次后这台设备会被记住，之后连点左上角 Logo 10 下就能解锁。
        </p>
        {/* autocomplete=off + 不给 name：别让浏览器把它记进表单历史 */}
        <input class="input" type="password" autoFocus autocomplete="off" data-lpignore="true" placeholder="令牌" value={v}
          onInput={(e) => setV((e.target as HTMLInputElement).value)} style={{ width: '100%' }} />
        {err && <div class="error" style={{ marginTop: 8 }}>{err}</div>}
        <div class="row" style={{ justifyContent: 'flex-end', marginTop: 14 }}>
          {unlocked.value && <button type="button" class="btn" onClick={() => void lockAndReload()}>上锁</button>}
          {!unlocked.value && deviceToken.value && <button type="button" class="btn danger" onClick={() => { setToken(''); toast('已退出'); close(); }}>退出登录</button>}
          <button type="button" class="btn" onClick={close}>取消</button>
          <button class="btn primary" disabled={busy || !v.trim()}>确定</button>
        </div>
      </form>
    </Overlay>
  );
}
