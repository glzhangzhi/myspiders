import { useState } from 'preact/hooks';
import { api } from '../lib/api';
import { fmtBytes, fmtDE, fmtDur, fmtNum, fmtRel } from '../lib/format';
import { useQuery } from '../lib/query';
import { toast, toastError } from '../lib/toast';
import { Async, Bar, Card, Empty, Icon, Metric, Pill, SegBar, Well } from '../ui';
import { Joybuy } from './Joybuy';
import { spiders, statusOf } from '../shell/spiders';

interface Health {
  disk: Record<string, { bytes?: number; count?: number; total?: number; used?: number; pct?: number }>;
  mongo: { dbs: Record<string, { bytes: number; collections: number }>; total_bytes: number; error?: string };
  backup: { finished_at?: string; ok?: boolean; duration_seconds?: number; errors?: string[] };
  drive: { total: number; used: number; free: number } | null;
  cached_at?: number;
}

export function SystemPage() {
  const q = useQuery<Health>('/api/system/health', { staleMs: 60_000 });
  const failed = spiders.value.filter((s) => s.enabled && s.last_status === 'failed');
  const [busy, setBusy] = useState(false);
  const backup = async () => {
    if (!confirm('现在执行一次完整备份？（mongodump + rclone，可能要几分钟）')) return;
    setBusy(true);
    try { await api('/api/spiders/backup/trigger', { method: 'POST' }); toast('备份已开始，结果见爬虫管理', 'ok'); }
    catch (e) { toastError(e); } finally { setBusy(false); }
  };
  const enabled = spiders.value.filter((s) => s.enabled);
  const recent = [...spiders.value].filter((s) => s.last_run_at).sort((a, b) => (b.last_run_at ?? '').localeCompare(a.last_run_at ?? '')).slice(0, 8);
  const tally = { ok: 0, run: 0, fail: 0, idle: 0 };
  for (const s of enabled) {
    if (s.last_status === 'success') tally.ok++; else if (s.last_status === 'running') tally.run++;
    else if (s.last_status === 'failed') tally.fail++; else tally.idle++;
  }
  return (
    <div class="page">
      <Card title="爬虫" icon="activity" desc="本次启动以来的运行状态" sub={<Pill tone={failed.length ? 'red' : undefined}>{enabled.length - failed.length} / {enabled.length}</Pill>}>
        <div class="metrics">
          <Metric icon="bug" label="已注册" value={spiders.value.length} unit="个" sub={`${enabled.length} 个启用`} />
          <Metric icon="triangle-alert" label="失败" value={failed.length} unit="个" color={failed.length ? 'red' : undefined}
            sub={failed.map((s) => s.name).join('、') || '一切正常'} tip={failed.map((s) => `${s.name}：${s.last_error ?? ''}`).join('\n') || undefined} />
          <Async q={q} lines={1}>{(d) => (
            <Metric icon="hard-drive" label="系统盘" value={d.disk.system?.pct ?? 0} unit="%" color={(d.disk.system?.pct ?? 0) > 85 ? 'red' : undefined}
              sub={`${fmtBytes(d.disk.system?.used)} / ${fmtBytes(d.disk.system?.total)}`} />
          )}</Async>
          <Async q={q} lines={1}>{(d) => (
            <Metric icon="database" label="MongoDB" {...splitUnit(fmtBytes(d.mongo.total_bytes))} sub={`${Object.values(d.mongo.dbs).reduce((a, b) => a + b.collections, 0)} 个集合`} />
          )}</Async>
        </div>
        <Well label="启用中的爬虫" right={`${enabled.length} 个`}>
          <SegBar parts={[
            { label: '成功', value: tally.ok, color: 'green' },
            { label: '运行中', value: tally.run, color: 'yellow' },
            { label: '失败', value: tally.fail, color: 'red' },
            { label: '等待中', value: tally.idle, color: 'grey' },
          ]} />
        </Well>
        <Well label="最近运行" right={recent.length ? `最近 ${recent.length} 次` : undefined}>
          {!recent.length && <Empty>服务刚启动，还没有任务跑过</Empty>}
          <table class="table">
            <tbody>
              {recent.map((s) => {
                const st = statusOf(s);
                return <tr key={s.spider_id}><td>{s.name}</td><td><span class={`state ${st.tone ?? ''}`}><span class={`dot ${st.tone ?? ''} ${s.last_status === 'running' ? 'pulse' : ''}`} />{st.text}</span></td><td class="num muted">{fmtDur(s.last_duration_seconds)}</td><td class="num muted">{fmtRel(s.last_run_at)}</td></tr>;
              })}
            </tbody>
          </table>
        </Well>
      </Card>

      <div class="grid fit">
        <Card title="备份" icon="cloud-upload" desc="mongodump + rclone 到 Google Drive" sub={<button class="btn sm" disabled={busy} onClick={backup}>立即备份</button>}>
          <Async q={q}>{(d) => (
            <div class="col" style={{ gap: '10px' }}>
              <Well>
                <div class="row" style={{ alignItems: 'baseline' }}>
                  <BigRel iso={d.backup.finished_at} />
                  <span style={{ marginLeft: 'auto' }}>
                    {d.backup.finished_at
                      ? <Pill tone={d.backup.ok ? 'green' : 'red'}>{d.backup.ok ? '上次成功' : '上次失败'}</Pill>
                      : <Pill tone="dim">尚未备份</Pill>}
                  </span>
                </div>
                <div class="muted small" style={{ marginTop: 6 }}>{fmtDE(d.backup.finished_at)} · 耗时 {fmtDur(d.backup.duration_seconds)}</div>
              </Well>
              {d.backup.errors?.map((e) => <div class="error" key={e}>{e}</div>)}
              {d.drive && (
                <Well label="Google Drive" right={`${fmtBytes(d.drive.used)} / ${fmtBytes(d.drive.total)}`}>
                  <Bar pct={(d.drive.used / d.drive.total) * 100} color={d.drive.used / d.drive.total > 0.85 ? 'red' : undefined} />
                </Well>
              )}
            </div>
          )}</Async>
        </Card>

        <Card title="存储" icon="layers" desc="数据目录与各个库" sub={<span data-tip="磁盘统计有缓存，后台定时刷新">{q.data?.cached_at ? `${fmtRel(q.data.cached_at)}统计` : ''}</span>}>
          <Async q={q}>{(d) => (
            <Well>
              <table class="table">
                <tbody>
                  {Object.entries(d.disk).filter(([k]) => k !== 'system').map(([k, v]) => (
                    <tr key={k}><td><span class="row" style={{ gap: '8px' }}><Icon name="folder" size={14} />{k}</span></td><td class="num">{fmtBytes(v.bytes)}</td><td class="num muted">{fmtNum(v.count ?? 0)} 文件</td></tr>
                  ))}
                  {Object.entries(d.mongo.dbs).map(([k, v]) => (
                    <tr key={k}><td><span class="row" style={{ gap: '8px' }}><Icon name="database" size={14} />{k}</span></td><td class="num">{fmtBytes(v.bytes)}</td><td class="num muted">{v.collections} 集合</td></tr>
                  ))}
                </tbody>
              </table>
            </Well>
          )}</Async>
        </Card>
      </div>

      <Joybuy />
    </div>
  );
}

/** 「455 MB」→ value 455 + unit MB，让单位走小字。 */
function splitUnit(x: string): { value: string; unit?: string } {
  const m = /^([\d.,]+)\s*(.+)$/.exec(x);
  return m ? { value: m[1], unit: m[2] } : { value: x };
}

/** 「12 小时前」→ 大号细数字 12 + 小字「小时前」。 */
function BigRel(p: { iso?: string | null }) {
  if (!p.iso) return <span class="bignum">—</span>;
  const m = /^(\d+)\s*(.*)$/.exec(fmtRel(p.iso));
  return m ? <span class="bignum">{m[1]}<span class="unit">{m[2]}</span></span> : <span class="bignum" style={{ fontSize: '22px' }}>{fmtRel(p.iso)}</span>;
}
