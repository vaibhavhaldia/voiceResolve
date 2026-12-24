export class RequestError extends Error {
  readonly status: number;
  constructor(status: number, message: string) { super(message); this.status = status; }
}
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const result = await fetch(path, { ...options, cache: 'no-store' });
  if (!result.ok) {
    const body = await result.json().catch(() => ({}));
    throw new RequestError(result.status, body.error ?? 'Request failed.');
  }
  return result.json();
}
export const messageOf = (error: unknown) => error instanceof Error ? error.message : 'Could not reach the dashboard.';
export const isAuth = (error: unknown) => error instanceof RequestError && [401, 403].includes(error.status);
