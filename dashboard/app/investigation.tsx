'use client';

import { useChat } from '@ai-sdk/react';
import { DefaultChatTransport } from 'ai/ui';
import { useEffect, useState, type FormEvent } from 'react';
import type { InvestigationMessage } from '../lib/types';

const labels: Record<string, string> = {
  'identity.verify': 'Verify tenant access',
  'orders.get': 'Read order',
  'refunds.get': 'Read refund',
  'payments.get': 'Read payment',
  'customers.get': 'Read customer',
  'support.get_ticket': 'Read support ticket',
  'policies.search': 'Retrieve policy evidence',
};

export default function Investigation({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [query, setQuery] = useState('');
  const [transport] = useState(() => new DefaultChatTransport<InvestigationMessage>({
    api: '/api/investigations',
    prepareSendMessagesRequest({ messages }) {
      const last = messages.at(-1);
      const part = last?.role === 'user' ? last.parts.find(item => item.type === 'text') : undefined;
      return { body: { query: part?.text } };
    },
    async fetch(input, init) {
      const response = await fetch(input, init);
      if (response.status === 401 || response.status === 403) onUnauthorized();
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(detail.error ?? 'Could not start the investigation.');
      }
      return response;
    },
  }));
  const { messages, sendMessage, status, stop, setMessages, error, clearError } = useChat<InvestigationMessage>({ transport });
  const busy = status === 'submitted' || status === 'streaming';
  useEffect(() => () => { void stop(); }, [stop]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const question = query.trim();
    if (!question || busy) return;
    clearError();
    setMessages([]);
    void sendMessage({ text: question });
  }

  return <section className="panel detail-panel">
    <h2>Ask about a record or policy</h2>
    <form onSubmit={submit} className="detail-form">
      <label>Investigation question<input value={query} onChange={event => setQuery(event.target.value)} maxLength={500}
        placeholder="Check order VR-4812" required /></label>
      <div className="detail-actions">
        <button className="button primary" disabled={!query.trim() || busy}>Investigate</button>
        {busy && <button type="button" className="button" onClick={() => void stop()}>Stop</button>}
      </div>
    </form>
    {busy && <p role="status" className="muted">Investigation in progress…</p>}
    {error && <p className="notice notice-error" role="alert">{error.message}</p>}
    {messages.filter(message => message.role === 'assistant').map(message => <div className="investigation-results" key={message.id}>
      {message.parts.map((part, index) => {
        if (part.type === 'text') return <p className="investigation-answer" key={index}>{part.text}</p>;
        if (part.type !== 'data-investigation') return null;
        const item = part.data;
        if (item.kind === 'tool_finished') {
          return <div className="investigation-step" key={index}><strong>{labels[item.name] ?? item.name}</strong>
            <span>{item.ok ? 'Completed' : 'Unavailable'}</span></div>;
        }
        if (item.kind === 'tool_started') {
          const next = message.parts[index + 1];
          if (next?.type === 'data-investigation' && next.data.kind === 'tool_finished') return null;
          return <div className="investigation-step" key={index}><strong>{labels[item.name] ?? item.name}</strong><span>Running</span></div>;
        }
        if (item.kind !== 'result') return null;
        return <div className="investigation-evidence" key={index}>
          <p className="muted">Outcome {item.status.replaceAll('_', ' ')}{item.reason ? ` · ${item.reason.replaceAll('_', ' ')}` : ''}</p>
          {Object.keys(item.record).length > 0 && <dl className="detail-facts">{Object.entries(item.record).map(([name, value]) =>
            <div key={name}><dt>{name.replaceAll('_', ' ')}</dt><dd>{value}</dd></div>)}</dl>}
          {item.citations.map(citation => <blockquote key={citation.citation_id}>
            <p>{citation.excerpt}</p><small>{citation.source} · {citation.citation_id}</small>
          </blockquote>)}
        </div>;
      })}
    </div>)}
  </section>;
}
