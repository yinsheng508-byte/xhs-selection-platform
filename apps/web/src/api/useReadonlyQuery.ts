import { computed, nextTick, onScopeDispose, ref, shallowRef, watch } from 'vue'
import {editionRevision,editionPath} from './edition'
import { ApiError, get, type QueryParams } from './request'

export function createQueryController<T>(load: (signal: AbortSignal) => Promise<T>) {
  const data = shallowRef<T | null>(null)
  const error = shallowRef<ApiError | null>(null)
  const loading = ref(false)
  const refreshing = ref(false)
  const lastReadAt = ref<string | null>(null)
  let sequence = 0
  let current: AbortController | undefined
  function cancel() { sequence++; current?.abort(); loading.value = false; refreshing.value = false }
  async function run(clear = false, background = false) {
    current?.abort()
    const id = ++sequence
    const controller = new AbortController(); current = controller
    loading.value = !background || data.value === null; refreshing.value = background && data.value !== null; error.value = null
    if (clear) { data.value = null; lastReadAt.value = null }
    try {
      const result = await load(controller.signal)
      if (id === sequence && !controller.signal.aborted) { data.value = result; lastReadAt.value = new Date().toISOString() }
    } catch (cause) {
      if (id === sequence && !controller.signal.aborted) error.value = cause instanceof ApiError ? cause : new ApiError('QUERY_FAILED','查询失败，请稍后重试',0,true)
    } finally { if (id === sequence) { loading.value = false; refreshing.value = false } }
  }
  return { data, error, loading, refreshing, lastReadAt, run, cancel }
}

export function useReadonlyQuery<T>(source: () => {path: string; params?: QueryParams}, options: { onRefresh?: () => void | Promise<unknown>; intervalMs?: number; autoRefresh?: boolean; isActive?: () => boolean } = {}) {
  const key = computed(() => { const s=source(); return JSON.stringify([s.path,editionPath(s.path)?editionRevision.value:0, Object.entries(s.params ?? {}).sort(([a],[b])=>a.localeCompare(b))]) })
  const controller = createQueryController<T>((signal) => { const s=source(); return get<T>(s.path,s.params,{signal}) })
  let disposed = false
  let previousIdentity = ''
  watch(key, () => {
    const s=source(); const {cursor,page,...filters}=s.params??{}
    const identity=JSON.stringify([s.path,Object.entries(filters).sort(([a],[b])=>a.localeCompare(b))])
    const clear=identity!==previousIdentity; previousIdentity=identity
    void controller.run(clear)
  }, { immediate:true })
  async function refresh() {
    if (disposed) return
    const before=key.value
    await options.onRefresh?.()
    await nextTick()
    if (disposed) return
    // A URL cursor reset already triggers the watcher; avoid a duplicate GET.
    if (before===key.value) await controller.run()
  }
  // Browsing views opt out; background reads never interrupt an active user request.
  const reread=() => {
    if (options.autoRefresh!==false && !document.hidden && (options.isActive?.()??true)
      && !controller.loading.value && !controller.refreshing.value) void controller.run(false,true)
  }
  const timer=options.autoRefresh===false?undefined:setInterval(reread,options.intervalMs??60000)
  if (options.autoRefresh!==false) document.addEventListener('visibilitychange',reread)
  onScopeDispose(() => { disposed = true; clearInterval(timer); document.removeEventListener('visibilitychange',reread); controller.cancel() })
  return { ...controller, refresh }
}
