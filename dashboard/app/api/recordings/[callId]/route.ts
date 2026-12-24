import { handle, recording } from '../../../../lib/server';
export async function GET(request: Request, { params }: { params: Promise<{ callId: string }> }) {
  return handle(async () => recording(request, (await params).callId));
}
