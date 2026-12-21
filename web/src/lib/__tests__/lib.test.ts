import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fmtBytes, fmtDE, fmtDur, fmtLeft, fmtRel, localStamp } from '../format';
import { fuzzy } from '../../shell/Palette';
import { legacyHashRoute } from '../../shell/nav';

describe('format', () => {
  it('fmtDE 按德国时区显示，空值是破折号', () => {
    expect(fmtDE('2026-07-01T10:00:00Z')).toContain('12:00'); // 夏令时 UTC+2
    expect(fmtDE('2026-12-01T10:00:00Z')).toContain('11:00'); // 冬令时 UTC+1
    expect(fmtDE(null)).toBe('—');
    expect(fmtDE('garbage')).toBe('—');
  });
  it('fmtDE 接受 epoch 秒', () => {
    expect(fmtDE(1782900000)).not.toBe('—');
  });
  it('fmtRel', () => {
    const now = Date.parse('2026-11-03T12:00:00Z');
    expect(fmtRel('2026-11-03T11:59:50Z', now)).toBe('刚刚');
    expect(fmtRel('2026-11-03T11:55:00Z', now)).toBe('5 分钟前');
    expect(fmtRel('2026-11-03T15:00:00Z', now)).toBe('3 小时后');
  });
  it('fmtLeft 精确到时分 / 天时，向下取整', () => {
    const now = Date.parse('2026-11-03T12:00:00Z');
    expect(fmtLeft('2026-11-03T12:45:30Z', now)).toBe('45 分钟后');
    expect(fmtLeft('2026-11-03T14:15:00Z', now)).toBe('2 小时 15 分后');
    expect(fmtLeft('2026-11-10T07:59:00Z', now)).toBe('6 天 19 小时后');
    expect(fmtLeft('2026-11-03T11:00:00Z', now)).toBe('即将');
  });
  it('fmtBytes / fmtDur', () => {
    expect(fmtBytes(0)).toBe('0 B');
    expect(fmtBytes(1536)).toBe('1.5 KB');
    expect(fmtBytes(5 * 1024 ** 3)).toBe('5.0 GB');
    expect(fmtDur(3.2)).toBe('3.2 秒');
    expect(fmtDur(125)).toBe('2 分 5 秒');
  });
  it('localStamp 补零', () => {
    expect(localStamp(new Date(2026, 0, 5, 7, 3))).toBe('2026-01-05 07:03');
  });
});

describe('palette fuzzy', () => {
  it('子串与按序子序列都算命中', () => {
    expect(fuzzy('nin', 'Nintendo')).toBe(true);
    expect(fuzzy('ntd', 'Nintendo')).toBe(true);
    expect(fuzzy('菜', '菜谱')).toBe(true);
    expect(fuzzy('xyz', 'Nintendo')).toBe(false);
    expect(fuzzy('', 'anything')).toBe(true);
  });
});

describe('旧书签', () => {
  it('#mercor / #agent 映射到新路由', () => {
    expect(legacyHashRoute('#mercor')).toBe('/dashboard/mercor');
    expect(legacyHashRoute('#agent')).toBe('/dashboard/claude_usage');
    expect(legacyHashRoute('')).toBeNull();
  });
});

describe('api', () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear(); vi.resetModules(); });
  it('带 x-token，401 时弹出令牌框', async () => {
    const { setToken, tokenPrompt } = await import('../token');
    const { api, ApiError } = await import('../api');
    setToken('t1');
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'invalid admin token' }), { status: 401 }));
    vi.stubGlobal('fetch', fetchMock);
    await expect(api('/api/x')).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock.mock.calls[0][1].headers['x-token']).toBe('t1');
    expect(tokenPrompt.value).toBe(true);
  });
  it('本标签页解锁的管理员令牌优先于设备令牌；上锁后回到设备令牌', async () => {
    sessionStorage.setItem('myspiders-token-full', 'FULL');
    localStorage.setItem('myspiders-token', 'GUEST');
    const { token, unlocked, lock } = await import('../token');
    expect(token.value).toBe('FULL');
    expect(unlocked.value).toBe(true);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 200 })));
    await lock();
    expect(token.value).toBe('GUEST');
    expect(sessionStorage.getItem('myspiders-token-full')).toBeNull();
  });
  it('输入管理员令牌（隐私模式开着）：设备上存访客令牌，管理员令牌只进 sessionStorage', async () => {
    const { acceptToken, token } = await import('../token');
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const t = (init?.headers as Record<string, string> | undefined)?.['x-token'];
      if (url === '/api/privacy/whoami') return new Response(JSON.stringify({ valid: true, full: t === 'FULL', privacy: t === 'FULL' }));
      if (url === '/api/privacy/guest-token') return new Response(JSON.stringify({ token: 'GUEST' }));
      return new Response('{}');
    });
    vi.stubGlobal('fetch', fetchMock);
    expect(await acceptToken(' FULL ')).toBe('unlocked');
    expect(localStorage.getItem('myspiders-token')).toBe('GUEST');
    expect(sessionStorage.getItem('myspiders-token-full')).toBe('FULL');
    expect(token.value).toBe('FULL');
  });
  it('管理员令牌解锁时顺手领设备钥匙；之后凭钥匙解锁，钥匙失效就删掉', async () => {
    const { acceptToken, lock, unlockWithDevice, token } = await import('../token');
    let revoked = false;
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const t = (init?.headers as Record<string, string> | undefined)?.['x-token'];
      if (url === '/api/privacy/whoami') {
        const full = t === 'FULL' || (t === 'dk_1' && !revoked);
        return new Response(JSON.stringify({ valid: full || t === 'GUEST', full, privacy: full }));
      }
      if (url === '/api/privacy/guest-token') return new Response(JSON.stringify({ token: 'GUEST' }));
      if (url === '/api/privacy/devices') return new Response(JSON.stringify({ key: 'dk_1' }), { status: t === 'FULL' ? 200 : 401 });
      return new Response('{}');
    });
    vi.stubGlobal('fetch', fetchMock);
    expect(await unlockWithDevice()).toBe('none');
    await acceptToken('FULL');
    expect(localStorage.getItem('myspiders-device-key')).toBe('dk_1');
    await lock();
    expect(token.value).toBe('GUEST');
    expect(await unlockWithDevice()).toBe('unlocked');
    expect(token.value).toBe('dk_1');
    await lock();
    revoked = true;
    expect(await unlockWithDevice()).toBe('revoked');
    expect(localStorage.getItem('myspiders-device-key')).toBeNull();
    expect(token.value).toBe('GUEST');
  });
  it('连点计数：10 下才算，间隔太长从头数', async () => {
    const { makeTapCounter } = await import('../token');
    const tap = makeTapCounter(10, 800);
    let t = 1000;
    for (let i = 0; i < 9; i++) expect(tap((t += 300))).toBe(false);
    expect(tap((t += 2000))).toBe(false); // 断了，从 1 重新数
    for (let i = 0; i < 8; i++) expect(tap((t += 300))).toBe(false);
    expect(tap((t += 300))).toBe(true);
    expect(tap((t += 300))).toBe(false); // 数满清零
  });
  it('POST 对象自动 JSON 序列化', async () => {
    const { api } = await import('../api');
    const fetchMock = vi.fn().mockResolvedValue(new Response('{"ok":true}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    expect(await api('/api/y', { body: { a: 1 } })).toEqual({ ok: true });
    const init = fetchMock.mock.calls[0][1];
    expect(init.method).toBe('POST');
    expect(init.body).toBe('{"a":1}');
  });
});

describe('query 缓存', () => {
  it('同一个 key 的并发请求只发一次', async () => {
    const { fetchKey, _resetQueryCache } = await import('../query');
    _resetQueryCache();
    let n = 0;
    const fetcher = () => new Promise<number>((r) => setTimeout(() => r(++n), 5));
    const [a, b] = await Promise.all([fetchKey('/k', fetcher), fetchKey('/k', fetcher)]);
    expect(a).toBe(1); expect(b).toBe(1); expect(n).toBe(1);
  });
});
