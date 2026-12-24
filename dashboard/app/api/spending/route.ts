import { ApiError, backend, body, handle, json, requireAdmin } from '../../../lib/server';

export async function GET(request: Request) {
  return handle(async () => {
    const session = await requireAdmin(request);
    const result = await backend(session, '/admin/spending');
    return json(await result.json());
  });
}

export async function POST(request: Request) {
  return handle(async () => {
    const session = await requireAdmin(request, true);
    const { action, ...value } = await body(request);
    const quotes = '/telephony/billable-quotes';
    const byok = '/admin/byok';
    switch (action) {
      case 'save': return json(await (await backend(session, byok, { method: 'PUT', body: value })).json());
      case 'disable': return json(await (await backend(session, byok, { method: 'DELETE' })).json());
      case 'validate': return json(await (await backend(session, byok + '/validate', { method: 'POST' })).json());
      case 'quote': return json(await (await backend(session, quotes, { method: 'POST', body: value })).json());
      case 'decide': {
        const { quote_id, ...decision } = value;
        if (typeof quote_id !== 'string' || !/^[0-9a-f-]{36}$/.test(quote_id)) throw new ApiError(422, 'Invalid quote.');
        return json(await (await backend(session, `${quotes}/${quote_id}/decision`, { method: 'POST', body: decision })).json());
      }
      default: throw new ApiError(422, 'Choose a spending action.');
    }
  });
}
