import { handle, login, logout, identity } from '../../../lib/server';

export async function POST(request: Request) { return handle(() => login(request)); }
export async function DELETE(request: Request) { return handle(async () => logout(request)); }
export async function GET(request: Request) { return handle(() => identity(request)); }
