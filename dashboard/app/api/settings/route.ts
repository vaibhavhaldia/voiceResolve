import { handle, saveSettings } from '../../../lib/server';
export async function PUT(request: Request) { return handle(() => saveSettings(request)); }
