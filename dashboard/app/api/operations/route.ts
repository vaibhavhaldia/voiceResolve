import { handle, saveOperations } from '../../../lib/server';
export async function POST(request: Request) { return handle(() => saveOperations(request)); }
