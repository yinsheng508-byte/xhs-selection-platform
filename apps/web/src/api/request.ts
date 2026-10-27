import {pinnedDataset,editionPath} from './edition'
import type { Error as ErrorContract } from './types'

export type QueryParams = Record<string, string | number | boolean | null | undefined>
export class ApiError extends Error {
  constructor(public code: string, message: string, public status = 0, public retryable = false) {
    super(message); this.name = 'ApiError'
  }
}

export async function get<T>(path: string, params: QueryParams = {}, options: {signal?: AbortSignal; timeoutMs?: number} = {}): Promise<T> {
  if (!/^\/api\/v1\/[\w/:-]+$/.test(path)) throw new ApiError('INVALID_ENDPOINT', '查询地址无效')
  const url = new URL(path, window.location.origin)
  for (const [key, value] of Object.entries(params)) if (value !== null && value !== undefined && value !== '') url.searchParams.set(key, String(value))
  if(editionPath(path)&&pinnedDataset.value&&!url.searchParams.has('dataset_id'))url.searchParams.set('dataset_id',pinnedDataset.value)
  const controller = new AbortController()
  let timedOut = false
  const abort = () => controller.abort()
  if (options.signal?.aborted) abort()
  options.signal?.addEventListener('abort', abort, {once:true})
  const timer = setTimeout(() => { timedOut = true; abort() }, options.timeoutMs ?? 10000)
  try {
    const response = await fetch(url, { method:'GET', signal:controller.signal, credentials:'same-origin', headers:{Accept:'application/json'} })
    if(response.status===401&&path!=='/api/v1/workbench/me')window.dispatchEvent(new Event('workbench-session-expired'))
    let body: unknown
    try { body = await response.json() }
    catch { throw new ApiError('INVALID_RESPONSE', '数据源返回了无法读取的响应', response.status, true) }
    const error = body && typeof body === 'object' && 'error' in body ? (body as {error: Partial<ErrorContract>}).error : null
    if (response.status===410) throw new ApiError('DATASET_EXPIRED','此数据版已失效，请点击加载当前版',410)
    if (error || !response.ok) throw new ApiError(typeof error?.code === 'string' ? error.code : 'HTTP_ERROR', typeof error?.message === 'string' ? error.message : '查询失败，请稍后重试', response.status, error?.retryable ?? response.status >= 500)
    if(editionPath(path)&&!pinnedDataset.value&&body&&typeof body==='object'&&'dataset_id' in body&&typeof body.dataset_id==='string')pinnedDataset.value=body.dataset_id
    return body as T
  } catch (error) {
    if (timedOut) throw new ApiError('TIMEOUT', '查询超时，请稍后重试', 0, true)
    if (options.signal?.aborted) throw new DOMException('Query cancelled', 'AbortError')
    if (error instanceof ApiError) throw error
    throw new ApiError('NETWORK_ERROR', '无法连接数据源', 0, true)
  } finally {
    clearTimeout(timer); options.signal?.removeEventListener('abort', abort)
  }
}
