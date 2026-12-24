import { json, localOrigin } from '../../lib/server';

export const dynamic = 'force-dynamic';

export async function GET() {
  try {
    const result = await fetch(localOrigin('business') + '/readyz', {
      signal: AbortSignal.timeout(5000), cache: 'no-store', redirect: 'error',
    });
    if (result.ok && (await result.json()).status === 'ready') return json({ status: 'ready' });
  } catch { /* Report only the readiness state. */ }
  return json({ status: 'unavailable' }, 503);
}
