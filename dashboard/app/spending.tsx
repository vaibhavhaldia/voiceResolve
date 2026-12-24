'use client';

import { useEffect, useState, type FormEvent } from 'react';
import { isAuth, messageOf, request } from '../lib/client';
import type { Quote, SpendingReport } from '../lib/types';

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 6 });
const providers: Record<string, string> = { openai: 'OpenAI', anthropic: 'Anthropic', twilio: 'Twilio', whatsapp: 'WhatsApp' };
const amount = (value: number | string) => usd.format(Number(value));

export default function Spending({ onUnauthorized, refresh }: { onUnauthorized: () => void; refresh: number }) {
  const [report, setReport] = useState<SpendingReport>();
  const [review, setReview] = useState(false);
  const [channel, setChannel] = useState<Quote['channel']>('pstn');
  const [quote, setQuote] = useState<Quote>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; error: boolean }>();

  function handleError(error: unknown) {
    if (isAuth(error)) onUnauthorized();
    else setNotice({ text: messageOf(error), error: true });
  }

  useEffect(() => {
    const controller = new AbortController();
    request<SpendingReport>('/api/spending', { signal: controller.signal }).then(setReport).catch(error => {
      if (!controller.signal.aborted) handleError(error);
    });
    return () => controller.abort();
  }, [refresh]);

  async function action<T>(data: object, success: string, apply?: (result: T) => void) {
    if (busy) return;
    setBusy(true);
    setNotice(undefined);
    try {
      const result = await request<T>('/api/spending', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
      });
      apply?.(result);
      setNotice({ text: success, error: false });
      setReport(await request<SpendingReport>('/api/spending'));
    } catch (error) { handleError(error); }
    finally { setBusy(false); }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    const credentialInput = form.elements.namedItem('credential') as HTMLInputElement;
    credentialInput.value = '';
    void action({ action: 'save', ...values }, 'Request-only settings saved.');
  }

  function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void action<Quote>({ action: 'quote', channel, destination: form.get('destination'),
      max_seconds: channel === 'pstn' ? Number(form.get('max_seconds')) : 0, estimate_usd: form.get('estimate_usd') },
    'Quote ready for review.', setQuote);
  }

  function decide(approved: boolean) {
    if (!quote) return;
    void action<Quote>({ action: 'decide', quote_id: quote.quote_id, fingerprint: quote.fingerprint, approved },
      approved ? 'Approval recorded. External dispatch remains disabled.' : 'Quote rejected.', setQuote);
  }

  return <>
    {notice && <p role={notice.error ? 'alert' : 'status'} className={notice.error ? 'notice notice-error' : 'success'}>{notice.text}</p>}
    {!report ? !notice && <p role="status">Loading spending report…</p> : <>
      <div className="spend-grid">
        <div className="panel detail-panel spend-stat"><h2>Recorded external spend</h2><strong>{amount(report.external_spend_usd)}</strong></div>
        <div className="panel detail-panel spend-stat"><h2>Enforced external budget</h2><strong>{amount(report.enforced_external_budget_usd)}</strong></div>
        <div className="panel detail-panel spend-stat"><h2>Paid dispatch</h2><strong>Disabled</strong></div>
      </div>
      <section className="panel">
        <div className="panel-heading"><div><h2>Local usage</h2><p>{report.calls_today} local calls and {report.messages_today} simulated messages admitted today (UTC).</p></div></div>
        {report.local_usage.length ? <div className="table-scroll"><table>
          <thead><tr><th>Capability</th><th>Provider</th><th>Operation</th><th>Completed</th><th>Failed</th><th>Cancelled</th><th>Pending</th></tr></thead>
          <tbody>{report.local_usage.map(row => <tr key={`${row.capability}/${row.provider}/${row.operation}`}>
            <td>{row.capability}</td><td>{row.provider}</td><td>{row.operation}</td><td>{row.succeeded}</td>
            <td>{row.failed}</td><td>{row.cancelled}</td><td>{row.pending}</td></tr>)}</tbody>
        </table></div> : <p className="usage-empty muted">No metered local provider operations recorded.</p>}
      </section>
      <div><button type="button" className="button" aria-expanded={review} aria-controls="request-only"
        onClick={() => setReview(open => !open)}>{review ? 'Hide request-only settings' : 'Review request-only settings'}</button></div>
      {review && <div id="request-only" className="external-review">
        <p className="notice">Long sessions, repeated or automated requests, and large evaluations can increase provider costs.
          Estimates may differ from provider bills. Provider-side caps apply independently. This deployment blocks paid dispatch.</p>
        <div className="config-grid">
          <section className="panel detail-panel">
            <h2>Bring your own key</h2>
            {report.byok && <p className="muted">{providers[report.byok.provider]} {report.byok.credential} · Request only · Approval required.
              {' '}{amount(report.byok.monthly_cap_usd)} estimated monthly cap, {amount(report.byok.session_cap_usd)} per session.</p>}
            {!report.vault_ready && <p className="notice">Configure the vault key on the business server to save a credential.</p>}
            <form className="detail-form" onSubmit={save} autoComplete="off">
              <label>Provider<select name="provider" defaultValue={report.byok?.provider}>
                {Object.entries(providers).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
              </select></label>
              <label>Provider credential<input type="password" name="credential" autoComplete="new-password"
                minLength={8} maxLength={512} required /></label>
              <label>Estimated monthly cap (USD)<input name="monthly_cap_usd" type="number" min="0.000001" max="999999"
                step="0.000001" defaultValue={report.byok?.monthly_cap_usd ?? '5'} required /></label>
              <label>Estimated per-session cap (USD)<input name="session_cap_usd" type="number" min="0.000001" max="999999"
                step="0.000001" defaultValue={report.byok?.session_cap_usd ?? '1'} required /></label>
              <div className="detail-actions"><button className="button primary" disabled={busy || !report.vault_ready}>
                {report.byok ? 'Save and rotate key' : 'Save request-only setup'}</button></div>
            </form>
            {report.byok && <div className="detail-actions">
              <button className="button" disabled={busy || !report.vault_ready}
                onClick={() => void action({ action: 'validate' }, 'Local vault verified. No provider contacted.')}>Validate local vault</button>
              <button className="button" disabled={busy}
                onClick={() => void action({ action: 'disable' }, 'Request-only configuration disabled and credential removed.')}>Disable request-only setup</button>
            </div>}
          </section>
          <section className="panel detail-panel">
            <h2>Review a hypothetical quote</h2>
            <p className="muted">{report.quotes.pending} pending · {report.quotes.approved} approved · {report.quotes.rejected} rejected</p>
            <form className="detail-form" onSubmit={prepare}>
              <label>Channel<select value={channel} onChange={e => setChannel(e.target.value as Quote['channel'])}>
                <option value="pstn">PSTN call</option><option value="whatsapp">WhatsApp message</option>
              </select></label>
              <label>Destination<input name="destination" placeholder="+15550101234" maxLength={64} required /></label>
              {channel === 'pstn' && <label>Maximum duration (seconds)<input name="max_seconds" type="number" min="1" max="180" defaultValue="30" required /></label>}
              <label>Estimated charge (USD)<input name="estimate_usd" type="number" min="0.000001" max="999999"
                step="0.000001" defaultValue="0.05" required /></label>
              <div className="detail-actions"><button className="button" disabled={busy}>Prepare quote</button></div>
            </form>
            {quote && <div className="quote-review">
              <h3>Confirm exact scope</h3>
              <dl className="detail-facts">
                <div><dt>Scope</dt><dd>{quote.channel === 'pstn' ? 'PSTN call' : 'WhatsApp message'} · {quote.destination}</dd></div>
                <div><dt>Maximum duration</dt><dd>{quote.channel === 'pstn' ? `${quote.max_seconds} seconds` : 'One message'}</dd></div>
                <div><dt>Estimated charge</dt><dd>{amount(quote.estimate_usd)}</dd></div>
                <div><dt>Expires</dt><dd>{new Date(quote.expires_at).toLocaleString()}</dd></div>
                <div><dt>Decision</dt><dd>{quote.decision}</dd></div>
              </dl>
              {quote.decision === 'pending' && <div className="detail-actions">
                <button className="button primary" disabled={busy} onClick={() => decide(true)}>Approve quote</button>
                <button className="button" disabled={busy} onClick={() => decide(false)}>Reject quote</button>
              </div>}
            </div>}
          </section>
        </div>
      </div>}
    </>}
  </>;
}
