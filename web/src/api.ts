export type Session = { role: 'owner' | 'reader' }
export type SourceFile = {
  file_id: string
  relative_path: string
  observed_revision_id: string | null
  status: string
}
export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}
async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, {...options, credentials: 'same-origin', cache: 'no-store'})
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new ApiError(response.status, payload.message || '连接工作台失败，请重试。')
  }
  return response.status === 204 ? undefined as T : response.json()
}
const sessionPath = '/v1/workbench/session'
export const api = {
  session: () => request<Session>(sessionPath),
  signIn: (credential: string) => request<Session>(sessionPath, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({credential}),
  }),
  signOut: () => request<void>(sessionPath, {method: 'DELETE'}),
  files: (offset: number, signal: AbortSignal) => request<SourceFile[]>(
    '/v1/files?' + new URLSearchParams({limit: '50', offset: String(offset)}), {signal}),
}
