'use client';

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { Activity, AudioLines, Check, ChevronLeft, ChevronRight, CircleAlert, Headphones,
  LayoutDashboard, LogOut, Phone, Play, RefreshCw, Search, Settings, ShieldCheck, Wallet } from 'lucide-react';
import type { AdminIdentity, DashboardData, MobileCall, OperationPolicy, Recording, TelephonyCall, TenantSettings } from '../lib/types';

import { request, RequestError, messageOf, isAuth } from '../lib/client';
import Investigation from './investigation';
import Spending from './spending';

type View = 'overview' | 'calls' | 'recordings' | 'settings' | 'investigation' | 'spending';
const views = [
  { id: 'overview', title: 'Overview', icon: LayoutDashboard },
  { id: 'calls', title: 'Live calls', icon: Phone },
  { id: 'recordings', title: 'Recordings', icon: Headphones },
  { id: 'investigation', title: 'Investigation', icon: Search },
  { id: 'spending', title: 'Usage & spending', icon: Wallet },
  { id: 'settings', title: 'Configuration', icon: Settings },
] as const;

const time = (date: string | null) => date ? new Date(date).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
const duration = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
const short = (id: string) => id.slice(0, 8);

function Brand() {
  return <div className="brand"><span className="brand-mark"><AudioLines size={23} strokeWidth={2.2} /></span><span>VoiceResolve<small>Tenant administration</small></span></div>;
}
function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <div className={`notice ${error ? 'notice-error' : ''}`} role={error ? 'alert' : 'status'}><CircleAlert size={17} />{children}</div>;
}
function Pill({ value, positive }: { value: string; positive?: boolean }) {
  const good = positive ?? ['active', 'answered', 'completed', 'available', 'enabled', 'listening', 'speaking'].includes(value);
  const bad = ['failed', 'rejected', 'revoked', 'expired', 'timed_out', 'error', 'disabled'].includes(value);
  return <span className={`pill ${good ? 'pill-good' : bad ? 'pill-bad' : ''}`}><span />{value.replaceAll('_', ' ')}</span>;
}
function SignIn({ onLogin, initialError }: { onLogin: (identity: AdminIdentity) => void; initialError?: string }) {
  const [tenant, setTenant] = useState('commerce');
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialError ?? '');
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError('');
    try {
      const admin = await request<AdminIdentity>('/api/session', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tenant: tenant.trim(), token: token.trim() }) });
      setToken(''); onLogin(admin);
    } catch (err) { setError(messageOf(err)); } finally { setBusy(false); }
  }
  return <main className="login-layout"><div className="login-box">
    <Brand /><div className="login-divider" />
    <h1>Sign in</h1><p>Access your tenant’s calls, recordings and settings with an administrator token.</p>
    <form onSubmit={submit} className="login-form">
      <label htmlFor="tenant">Tenant</label><input id="tenant" value={tenant} onChange={e => setTenant(e.target.value)} autoComplete="organization" required />
      <label htmlFor="token">Admin access token</label><input id="token" type="password" value={token} onChange={e => setToken(e.target.value)}
        placeholder="Paste 43-character access token" autoComplete="off" spellCheck={false} required />
      {error ? <Notice error>{error}</Notice> : null}
      <button className="button primary" disabled={busy || !tenant.trim() || !token.trim()}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
    <div className="login-footer"><ShieldCheck size={15} /> Local development workspace</div>
  </div></main>;
}

function PageHeader({ title, subtitle, action }: { title: string; subtitle: string; action?: ReactNode }) {
  return <div className="page-heading"><div><h1>{title}</h1><p>{subtitle}</p></div>{action}</div>;
}
function Panel({ title, subtitle, action, children }: { title: string; subtitle?: string; action?: ReactNode; children: ReactNode }) {
  return <section className="panel"><div className="panel-heading"><div><h2>{title}</h2>{subtitle ? <p>{subtitle}</p> : null}</div>{action}</div>{children}</section>;
}
function Empty({ text }: { text: string }) { return <div className="empty">{text}</div>; }
function Pager({ offset, total, change }: { offset: number; total: number; change: (offset: number) => void }) {
  if (total <= 50 && offset === 0) return null;
  return <div className="pager"><span>{total ? `${Math.min(offset + 1, total)}–${Math.min(offset + 50, total)} of ${total}` : '0 records'}</span><div>
    <button className="button icon-button" aria-label="Previous page" disabled={!offset} onClick={() => change(Math.max(0, offset - 50))}><ChevronLeft size={17} /></button>
    <button className="button icon-button" aria-label="Next page" disabled={offset + 50 >= total} onClick={() => change(offset + 50)}><ChevronRight size={17} /></button>
  </div></div>;
}

type CallRow = { id: string; channel: string; principal: string; context: string; status: string; date: string; activity: string };
const mobileRow = (call: MobileCall): CallRow => ({ id: call.session_id, channel: 'Mobile', principal: call.principal_id,
  context: call.mode === 'business' ? 'Business support' : 'Conversation', status: call.state, date: call.ended_at ?? call.started_at, activity: call.ended_at || call.state === 'ended' || call.state === 'error' ? '—' : call.activity });
const telephonyRow = (call: TelephonyCall): CallRow => ({ id: call.call_id, channel: 'SIP', principal: call.principal_id,
  context: `Ext. ${call.destination}`, status: call.status, date: call.ended_at ?? call.created_at, activity: call.codec });
function CallTable({ rows, empty }: { rows: CallRow[]; empty: string }) {
  if (!rows.length) return <Empty text={empty} />;
  return <div className="table-scroll"><table><thead><tr><th>Call ID / channel</th><th>Principal</th><th>Context</th><th>Status</th><th>Activity</th><th>Time</th></tr></thead><tbody>
    {rows.map(row => <tr key={row.id}><td><div className="cell-main mono" title={row.id}>{short(row.id)}</div><div className="cell-subtle">{row.channel}</div></td><td>{row.principal}</td><td>{row.context}</td><td><Pill value={row.status} /></td><td className="capitalize">{row.activity}</td><td className="time">{time(row.date)}</td></tr>)}
  </tbody></table></div>;
}
function metric(label: string, value: string | number, info: string, icon: ReactNode) {
  return <div className="metric" key={label}><div className="metric-top"><span>{label}</span><span className="metric-icon">{icon}</span></div><strong>{value}</strong><div className="metric-note">{info}</div></div>;
}
function Calls({ data, offset, setOffset, overview }: { data: DashboardData; offset: number; setOffset: (offset: number) => void; overview: boolean }) {
  const active = [...(data.voice?.active.map(mobileRow) ?? []), ...data.calls.active.map(telephonyRow)];
  const recent = data.calls.recent.map(telephonyRow);
  const recentMobile = data.voice?.recent.map(mobileRow) ?? [];
  return <>
    {overview ? <div className="metrics">
      {metric('Active mobile calls', data.voice?.active_count ?? '—', data.voice ? 'Current voice gateway' : 'Gateway unavailable', <AudioLines size={19} />)}
      {metric('Active SIP calls', data.calls.active_count, 'Outbound local telephony', <Phone size={19} />)}
      {metric('Playable recordings', data.recordings.playable, `${data.recordings.total} total recordings`, <Headphones size={19} />)}
      {metric('Business support', data.settings.business_enabled ? 'Enabled' : 'Disabled', 'Tenant configuration', <ShieldCheck size={19} />)}
    </div> : null}
    {data.voice === null ? <Notice error>Mobile voice gateway unavailable. SIP call data is still available.</Notice> : null}
    <Panel title="Active calls" subtitle="Current mobile and outbound SIP sessions" action={<span className="live-label"><span />Live</span>}>
      <CallTable rows={active} empty="There are no active calls." />
      {data.calls.active_count > data.calls.active.length ? <div className="table-note">Showing the latest {data.calls.active.length} active SIP calls.</div> : null}
    </Panel>
    {recentMobile.length ? <Panel title="Recently ended mobile calls" subtitle="Recent sessions in the running voice gateway"><CallTable rows={recentMobile} empty="No recent mobile calls." /></Panel> : null}
    <Panel title="Recent SIP calls" subtitle="Completed and terminal outbound calls">
      <CallTable rows={overview ? recent.slice(0, 8) : recent} empty="No completed SIP calls yet." />
      {overview ? null : <Pager offset={offset} total={data.calls.recent_count} change={setOffset} />}
    </Panel>
  </>;
}
function Recordings({ data, offset, setOffset, onUnauthorized }: { data: DashboardData; offset: number; setOffset: (offset: number) => void; onUnauthorized: () => void }) {
  const [audio, setAudio] = useState<{ callId: string; url: string } | null>(null);
  const [loading, setLoading] = useState('');
  const [error, setError] = useState('');
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => { pending.current?.abort(); }, []);
  useEffect(() => () => { if (audio) URL.revokeObjectURL(audio.url); }, [audio]);
  useEffect(() => {
    if (audio && !data.recordings.items.some(item => item.call_id === audio.callId && item.playable)) setAudio(null);
  }, [audio, data.recordings.items]);
  async function play(recording: Recording) {
    pending.current?.abort();
    const controller = new AbortController(); pending.current = controller;
    setAudio(null); setLoading(recording.call_id); setError('');
    try {
      const response = await fetch(`/api/recordings/${recording.call_id}`, { signal: controller.signal, cache: 'no-store' });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new RequestError(response.status, detail.error ?? 'Recording unavailable.');
      }
      const blob = await response.blob();
      if (!controller.signal.aborted) setAudio({ callId: recording.call_id, url: URL.createObjectURL(blob) });
    } catch (err) {
      if (!controller.signal.aborted) { if (isAuth(err)) onUnauthorized(); else setError(messageOf(err)); }
    } finally { if (pending.current === controller) { setLoading(''); pending.current = null; } }
  }
  return <Panel title="Call recordings" subtitle={`${data.recordings.playable} available for playback · ${data.recordings.total} total`}>
    {error ? <div className="panel-notice"><Notice error>{error}</Notice></div> : null}
    {audio ? <div className="audio-player"><div><strong>Recording {short(audio.callId)}</strong><small>Consented local SIP call audio</small></div><audio aria-label="Recording playback" src={audio.url} controls autoPlay /><button className="button" onClick={() => setAudio(null)}>Close</button></div> : null}
    {data.recordings.items.length ? <div className="table-scroll"><table><thead><tr><th>Call ID</th><th>Consent</th><th>Duration</th><th>State</th><th>Expires</th><th>Action</th></tr></thead><tbody>
      {data.recordings.items.map(item => <tr key={item.call_id}><td className="mono" title={item.call_id}>{short(item.call_id)}</td><td><div>{item.consented_by}</div><div className="cell-subtle">{time(item.consented_at)}</div></td><td>{item.duration_seconds ? duration(item.duration_seconds) : '—'}</td><td><Pill value={!item.within_retention && item.state === 'available' ? 'expired' : item.state} positive={item.playable} /></td><td className="time">{time(item.expires_at)}</td><td>{item.playable ? <button className="button small" disabled={loading === item.call_id} onClick={() => void play(item)}><Play size={14} />{loading === item.call_id ? 'Loading…' : 'Play'}</button> : <span className="muted">Unavailable</span>}</td></tr>)}
    </tbody></table></div> : <Empty text="No consented call recordings yet." />}
    <Pager offset={offset} total={data.recordings.total} change={next => { setAudio(null); setOffset(next); }} />
  </Panel>;
}
function Toggle({ label, description, enabled, change }: { label: string; description: string; enabled: boolean; change: (value: boolean) => void }) {
  return <label className="toggle-row"><span><strong>{label}</strong><small>{description}</small></span><span className="switch"><input type="checkbox" checked={enabled} onChange={e => change(e.target.checked)} /><span /></span></label>;
}
function Configuration({ data, refresh, onUnauthorized }: { data: DashboardData; refresh: () => void; onUnauthorized: () => void }) {
  const [features, setFeatures] = useState(data.settings);
  const [policy, setPolicy] = useState({ enabled: data.operations.enabled, call: String(data.operations.call_daily_limit), message: String(data.operations.message_daily_limit) });
  const [featureDirty, setFeatureDirty] = useState(false);
  const [policyDirty, setPolicyDirty] = useState(false);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null);
  useEffect(() => { if (!featureDirty) setFeatures(data.settings); }, [data.settings]);
  useEffect(() => { if (!policyDirty) setPolicy({ enabled: data.operations.enabled, call: String(data.operations.call_daily_limit), message: String(data.operations.message_daily_limit) }); }, [data.operations]);
  function feature(key: 'business_enabled' | 'orders_enabled' | 'refunds_enabled', value: boolean) {
    setFeatures(previous => ({ ...previous, [key]: value })); setFeatureDirty(true); setNotice(null);
  }
  function operation(key: 'enabled' | 'call' | 'message', value: boolean | string) {
    setPolicy(previous => ({ ...previous, [key]: value })); setPolicyDirty(true); setNotice(null);
  }
  const validLimit = (value: string) => /^\d{1,5}$/.test(value) && Number(value) <= 10000;
  async function save(section: 'features' | 'policy', event: FormEvent) {
    event.preventDefault(); if (busy) return;
    setBusy(section); setNotice(null);
    try {
      if (section === 'features') {
        const form = { business_enabled: features.business_enabled, orders_enabled: features.orders_enabled, refunds_enabled: features.refunds_enabled };
        const saved = await request<TenantSettings>('/api/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(form) });
        setFeatures(saved); setFeatureDirty(false);
      } else {
        if (!validLimit(policy.call) || !validLimit(policy.message)) throw new Error('Enter limits between 0 and 10,000.');
        const saved = await request<OperationPolicy>('/api/operations', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: policy.enabled, call_limit: Number(policy.call), message_limit: Number(policy.message) }) });
        setPolicy({ enabled: saved.enabled, call: String(saved.call_daily_limit), message: String(saved.message_daily_limit) }); setPolicyDirty(false);
      }
      setNotice({ text: 'Configuration saved.', error: false }); refresh();
    } catch (err) { if (isAuth(err)) onUnauthorized(); else setNotice({ text: messageOf(err), error: true }); }
    finally { setBusy(''); }
  }
  return <>{notice ? notice.error ? <Notice error>{notice.text}</Notice> : <div className="success" role="status"><Check size={18} />{notice.text}</div> : null}
    <div className="config-grid">
      <Panel title="Business features" subtitle={`Controls for ${data.settings.display_name}`}>
        <form onSubmit={e => void save('features', e)}><div className="config-fields">
          <Toggle label="Business support" description="Enable authenticated business workflows." enabled={features.business_enabled} change={value => feature('business_enabled', value)} />
          <Toggle label="Order lookup" description="Allow authorized order status checks." enabled={features.orders_enabled} change={value => feature('orders_enabled', value)} />
          <Toggle label="Refund lookup" description="Allow authorized refund status checks." enabled={features.refunds_enabled} change={value => feature('refunds_enabled', value)} />
        </div><div className="form-footer"><button className="button primary" disabled={!featureDirty || !!busy}>{busy === 'features' ? 'Saving…' : 'Save business features'}</button></div></form>
      </Panel>
      <Panel title="Local service limits" subtitle="Admission policy for local calls and simulated notifications">
        <form onSubmit={e => void save('policy', e)}><div className="config-fields">
          <Toggle label="Local operations enabled" description="Allow new local operation admissions." enabled={policy.enabled} change={value => operation('enabled', value)} />
          <label className="limit-field">Daily call limit<input type="number" min="0" max="10000" step="1" value={policy.call} onChange={e => operation('call', e.target.value)} /><small>{data.operations.calls_today} calls admitted today (UTC)</small></label>
          <label className="limit-field">Daily simulated message limit<input type="number" min="0" max="10000" step="1" value={policy.message} onChange={e => operation('message', e.target.value)} /><small>{data.operations.messages_today} messages admitted today (UTC)</small></label>
        </div><div className="form-footer"><button className="button primary" disabled={!policyDirty || !!busy || !validLimit(policy.call) || !validLimit(policy.message)}>{busy === 'policy' ? 'Saving…' : 'Save local limits'}</button></div></form>
      </Panel>
    </div>
  </>;
}

function readView(): View {
  const hash = window.location.hash.slice(1);
  return views.some(view => view.id === hash) ? hash as View : 'overview';
}

export default function Dashboard() {
  const [identity, setIdentity] = useState<AdminIdentity | null | undefined>(undefined);
  const [loginError, setLoginError] = useState('');
  const [data, setData] = useState<DashboardData | null>(null);
  const [view, setView] = useState<View>('overview');
  const [recentOffset, setRecentOffset] = useState(0);
  const [recordingOffset, setRecordingOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [updated, setUpdated] = useState<Date | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  function signedOut() { setIdentity(null); setData(null); setError(''); setRecentOffset(0); setRecordingOffset(0); }
  useEffect(() => {
    const abort = new AbortController();
    setView(readView()); const hashChange = () => setView(readView()); window.addEventListener('hashchange', hashChange);
    request<AdminIdentity>('/api/session', { signal: abort.signal }).then(setIdentity).catch(err => {
      if (!abort.signal.aborted) { if (!isAuth(err)) setLoginError(messageOf(err)); setIdentity(null); }
    });
    return () => { abort.abort(); window.removeEventListener('hashchange', hashChange); };
  }, []);
  useEffect(() => {
    if (!identity) return;
    const abort = new AbortController(); let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      setLoading(true);
      try {
        const fetched = await request<DashboardData>(`/api/dashboard?recentOffset=${recentOffset}&recordingsOffset=${recordingOffset}`, { signal: abort.signal });
        if (!abort.signal.aborted) { setData(fetched); setUpdated(new Date()); setError(''); }
      } catch (err) {
        if (!abort.signal.aborted) { if (isAuth(err)) signedOut(); else setError(messageOf(err)); }
      } finally {
        if (!abort.signal.aborted) { setLoading(false); timer = setTimeout(poll, 5000); }
      }
    }
    void poll();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [identity, recentOffset, recordingOffset, refresh]);
  async function signOut() {
    try { await request('/api/session', { method: 'DELETE' }); signedOut(); }
    catch (err) { setError(messageOf(err)); }
  }
  if (identity === undefined) return <main className="login-layout"><div className="login-box"><Brand /><p role="status">Loading dashboard…</p></div></main>;
  if (!identity) return <SignIn initialError={loginError} onLogin={admin => { setLoginError(''); setIdentity(admin); setView('overview'); window.location.hash = 'overview'; }} />;
  const viewTitle = { overview: 'Overview', calls: 'Live calls', recordings: 'Recordings', settings: 'Configuration', investigation: 'Investigation', spending: 'Usage & spending' }[view];
  const subtitles = { overview: 'Call activity and service status for your tenant', calls: 'Monitor current sessions and recent telephony calls', recordings: 'Review consented call audio and retention status', settings: 'Manage business features and local operation limits', investigation: 'Verify tenant records and policy evidence', spending: 'Track local usage and review external spending requests' };
  return <div className="shell">
    <aside className="sidebar"><Brand /><nav aria-label="Dashboard navigation">{views.map(({ id, title, icon: Icon }) =>
      <a key={id} href={`#${id}`} className={view === id ? 'nav-link selected' : 'nav-link'} aria-current={view === id ? 'page' : undefined}><Icon size={19} strokeWidth={1.8} />{title}</a>)}</nav>
      <div className="sidebar-footer"><div className="tenant-avatar">{identity.tenant_id.slice(0, 2).toUpperCase()}</div><div className="tenant-info"><strong>{identity.tenant_id}</strong><span>{identity.principal_id} · Admin</span></div><button className="icon-button logout" onClick={() => void signOut()} aria-label="Sign out" title="Sign out"><LogOut size={19} /></button></div>
    </aside>
    <main className="main"><header className="topbar"><div className="tenant-crumb">{data?.settings.display_name ?? identity.tenant_id} <span>/</span> {viewTitle}</div><div className="topbar-status"><span className="local-dot" />Local environment</div></header>
      <div className="workspace"><PageHeader title={viewTitle} subtitle={subtitles[view]} action={view === 'investigation' ? undefined : <div className="refresh-group">
        {view !== 'spending' && <span>{updated ? `Updated ${updated.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}` : 'Loading'}</span>}
        <button className="button" onClick={() => setRefresh(x => x + 1)} disabled={view !== 'spending' && loading}><RefreshCw size={16} className={view !== 'spending' && loading ? 'spin' : ''} />Refresh</button>
      </div>} />
        {error ? <Notice error>{error} {data ? 'Displaying the last successful update.' : ''}</Notice> : null}
        {view === 'investigation' ? <Investigation onUnauthorized={signedOut} /> : view === 'spending' ? <Spending onUnauthorized={signedOut} refresh={refresh} /> : !data ? <div className="panel"><Empty text={loading ? 'Loading tenant data…' : 'Dashboard data unavailable. Check your local services.'} /></div> :
          view === 'overview' || view === 'calls' ? <Calls data={data} offset={recentOffset} setOffset={setRecentOffset} overview={view === 'overview'} /> :
          view === 'recordings' ? <Recordings data={data} offset={recordingOffset} setOffset={setRecordingOffset} onUnauthorized={signedOut} /> :
          <Configuration data={data} refresh={() => setRefresh(x => x + 1)} onUnauthorized={signedOut} />}
      </div>
    </main>
  </div>;
}
