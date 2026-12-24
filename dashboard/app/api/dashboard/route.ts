import { dashboard, handle } from '../../../lib/server';
export async function GET(request: Request) { return handle(() => dashboard(request)); }
