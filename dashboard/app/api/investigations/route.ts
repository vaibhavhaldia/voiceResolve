import { createUIMessageStream, createUIMessageStreamResponse } from 'ai';
import { ApiError, backend, body, handle, requireAdmin } from '../../../lib/server';
import type { InvestigationEvent, InvestigationMessage } from '../../../lib/types';

export async function POST(request: Request) {
  return handle(async () => {
    const session = await requireAdmin(request, true);
    const value = await body(request);
    const query = typeof value.query === 'string' ? value.query.trim() : '';
    if (!query || Array.from(query).length > 500) throw new ApiError(422, 'Enter an investigation question of up to 500 characters.');
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(60000)]);
    const response = await backend(session, '/admin/investigations', { method: 'POST', body: { query }, signal });
    if (!response.body || !response.headers.get('content-type')?.startsWith('application/x-ndjson')) {
      throw new ApiError(503, 'The investigation stream is unavailable.');
    }
    const stream = createUIMessageStream<InvestigationMessage>({
      onError: () => 'The local investigation stopped before returning a result.',
      async execute({ writer }) {
        writer.write({ type: 'start' });
        const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
        let buffered = '';
        let completed = false;
        try {
          for (;;) {
            const { value: chunk, done } = await reader.read();
            if (done) break;
            buffered += chunk;
            const lines = buffered.split('\n');
            buffered = lines.pop() ?? '';
            for (const line of lines.filter(Boolean)) {
              const event = JSON.parse(line) as InvestigationEvent;
              if (event.kind === 'error') throw new Error('Investigation failed');
              writer.write({ type: 'data-investigation', data: event });
              if (event.kind === 'result') {
                writer.write({ type: 'text-start', id: 'result' });
                writer.write({ type: 'text-delta', id: 'result', delta: event.reply });
                writer.write({ type: 'text-end', id: 'result' });
                completed = true;
              }
            }
          }
          if (!completed || buffered.trim()) throw new Error('Incomplete investigation');
          writer.write({ type: 'finish' });
        } finally {
          await reader.cancel().catch(() => {});
          reader.releaseLock();
        }
      },
    });
    return createUIMessageStreamResponse({ stream, headers: { 'Cache-Control': 'private, no-store' } });
  });
}
