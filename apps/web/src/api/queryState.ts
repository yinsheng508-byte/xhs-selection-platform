import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
export type QueryState = Record<string, string>
const booleans = new Set(['include_pending', 'include_deleted'])
const numbers = new Set(['sales_min', 'sales_max', 'fans_min', 'fans_max', 'shop_sales_min', 'shop_sales_max'])
const decimals = new Set(['price_min','price_max','growth_min','growth_max','shop_growth_min','shop_growth_max','ratio_min','ratio_max'])
const times = new Set(['seen_from', 'seen_to', 'success_from', 'success_to'])
const texts = new Set(['text', 'seller_id', 'name_text', 'shop_text'])
const views = new Set(['all', 'mine', 'growth', 'low-fan', 'sales-7d', 'favorites'])
const sorts = new Set(['created_at', 'last_seen_at', 'current_sales', 'current_price', 'current_fans', 'last_success_at', 'estimated_24h_growth', 'estimated_daily_revenue', 'seven_day_sales', 'name', 'category_name', 'shop_name', 'shop_sales', 'shop_growth', 'sales_fans_ratio', 'monitor_status'])
function boundedDecimal(value:string){
 if(!/^\d{1,21}(\.\d{1,8})?$/.test(value))return false
 const [whole,fraction='']=value.split('.')
 const integer=BigInt(whole!)
 return integer<100000000000000000000n || integer===100000000000000000000n&&!/[1-9]/.test(fraction)
}
export function parseQueryState(raw: Record<string, unknown>): QueryState {
  const result: QueryState = {}
  for (const [key, value] of Object.entries(raw)) {
    if (typeof value !== 'string') continue
    if (texts.has(key) && value.length > 0 && value.length <= 256) result[key] = value
    else if (booleans.has(key) && ['true', 'false'].includes(value)) result[key] = value
    else if (numbers.has(key) && /^\d{1,19}$/.test(value) && BigInt(value) <= 9223372036854775807n) result[key] = value
    else if (times.has(key) && /(Z|[+-]\d{2}:\d{2})$/.test(value) && !Number.isNaN(Date.parse(value))) result[key] = value
    else if (key === 'sales_precision' && ['exact', 'approximate', 'missing'].includes(value)) result[key] = value
    else if (key === 'sort_by' && sorts.has(value)) result[key] = value
    else if (key === 'sort_direction' && ['asc', 'desc'].includes(value)) result[key] = value
    else if (key === 'view' && value==='failed') result[key]='favorites'
    else if (key === 'view' && views.has(value)) result[key] = value
    else if (key === 'activity_scope' && ['recent','historical'].includes(value)) result[key]=value
    else if (key === 'category' && (value==='none'||/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(value))) result[key]=value
    else if (key === 'monitor_status' && ['active','paused','unavailable','removed','collected'].includes(value)) result[key]=value
    else if (decimals.has(key) && boundedDecimal(value)) result[key]=value
    else if (key === 'detail' && /^[A-Za-z0-9_-]{1,256}$/.test(value)) result[key]=value
    else if (key === 'range' && ['7d','30d'].includes(value)) result[key]=value
    else if (key === 'page' && /^[1-9]\d{0,6}$/.test(value) && Number(value)<=1000000) result[key]=value
    else if (key === 'cursor' && value.length <= 2048 && /^[A-Za-z0-9_=-]+$/.test(value)) result[key] = value
  }
  return result
}
export function useUrlQuery() {
  const route = useRoute()
  const router = useRouter()
  const state = computed(() => parseQueryState(route.query))
  function update(patch: QueryState, resetCursor = true) {
    const next = { ...state.value, ...patch }
    if (resetCursor) {delete next.cursor;delete next.page}
    return router.push({ path: route.path, query: parseQueryState(next) })
  }
  function refresh() {
    const next = { ...state.value }; delete next.cursor;delete next.page
    return router.replace({ path: route.path, query: next })
  }
  return { state, update, refresh }
}
