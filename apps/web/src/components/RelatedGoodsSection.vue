<script setup lang="ts">
import {ref,watch} from 'vue'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import {formatValue as formatDecimal,formatQuantity,formatGrowth,formatTime,formatEstimatedRevenue,growthDateLabel} from '../api/format'
import type {RelatedGoodsPage,RelatedGoodsQuery} from '../api/types'
import {safeLink} from '../api/monitor'
import QueryState from './QueryState.vue'
import CursorPager from './CursorPager.vue'
import StatusBadge from './StatusBadge.vue'
const props=defineProps<{id:string}>(),cursor=ref<string>()
const sortBy=ref<RelatedGoodsQuery['sort_by']>('last_seen_at'),sortDirection=ref<'asc'|'desc'>('desc')
function sortMetric(key:'estimated_24h_growth'|'estimated_daily_revenue'){
 sortDirection.value=sortBy.value===key&&sortDirection.value==='desc'?'asc':'desc'
 sortBy.value=key;cursor.value=undefined
}
watch(()=>props.id,()=>{cursor.value=undefined;sortBy.value='last_seen_at';sortDirection.value='desc'})
const {data,loading,error,refresh}=useReadonlyQuery<RelatedGoodsPage>(()=>({path:`/api/v1/monitoring/shops/${encodeURIComponent(props.id)}/goods`,params:{limit:50,cursor:cursor.value,sort_by:sortBy.value,sort_direction:sortDirection.value}}),{autoRefresh:false})
</script>
<template><section class="detail-section"><h3>关联商品</h3><QueryState :loading="loading" :has-data="!!data" :empty="!data?.items.length" :error="error?.message" @retry="refresh()"><div class="detail-table-scroll"><table class="compact-table related-goods-table"><thead><tr><th>商品</th><th>价格 / 累计</th><th :aria-sort="sortBy==='estimated_24h_growth'?(sortDirection==='asc'?'ascending':'descending'):'none'"><button class="related-metric-sort related-growth-sort" :aria-label="'商品日增，'+(sortBy==='estimated_24h_growth'&&sortDirection==='desc'?'切换升序':'切换降序')" @click="sortMetric('estimated_24h_growth')">商品日增 <span aria-hidden="true">{{sortBy==='estimated_24h_growth'?(sortDirection==='asc'?'↑':'↓'):'↕'}}</span></button></th><th class="related-revenue-column" :aria-sort="sortBy==='estimated_daily_revenue'?(sortDirection==='asc'?'ascending':'descending'):'none'"><button class="related-metric-sort related-revenue-sort" :aria-label="'销售额日增（预估），'+(sortBy==='estimated_daily_revenue'&&sortDirection==='desc'?'切换升序':'切换降序')" @click="sortMetric('estimated_daily_revenue')"><span class="related-revenue-heading">销售额日增<small>（预估）</small></span><span aria-hidden="true">{{sortBy==='estimated_daily_revenue'?(sortDirection==='asc'?'↑':'↓'):'↕'}}</span></button></th><th>监控状态</th></tr></thead><tbody><tr v-for="row in data?.items" :key="row.goods_id"><td><a :href="safeLink(row.goods_url)" target="_blank" rel="noopener noreferrer">{{row.title||row.goods_id}}</a><small>信息更新 {{formatTime(row.last_seen_at)}}</small></td><td>¥ {{formatDecimal(row.current_price)}}<small>累计 {{formatQuantity(row.current_sales,row.sales_precision)}}</small></td><td><span :class="row.estimated_24h_growth==null?'metric-missing':'growth-number'" :title="row.estimated_24h_growth==null?'暂无可用日增':'预估24小时销量增长'">{{formatGrowth(row.estimated_24h_growth,row.input_precision)}}</span><small v-if="row.growth_is_fallback">{{growthDateLabel(row)}}</small></td><td class="related-revenue-column"><span :class="formatEstimatedRevenue(row.estimated_24h_growth,row.current_price,row.input_precision)==='—'?'metric-missing':'growth-number'" title="商品日增 × 当前价格">{{formatEstimatedRevenue(row.estimated_24h_growth,row.current_price,row.input_precision)}}</span><small v-if="row.growth_is_fallback">{{growthDateLabel(row)}}</small></td><td><StatusBadge v-if="row.monitor_status" :code="row.monitor_status" kind="monitor" /><span v-else class="muted">未加入监控</span><RouterLink v-if="row.monitor_status&&row.monitor_status!=='removed'" :to="{path:'/goods',query:{detail:row.goods_id}}" class="text-button"> 查看详情</RouterLink></td></tr></tbody></table></div></QueryState><CursorPager v-if="data" :page="data" :loading="loading" @page="next=>cursor=next" /></section></template>

<style scoped>
.related-goods-table th:not(:first-child), .related-goods-table td:not(:first-child) { white-space: nowrap; }
.related-metric-sort { display:inline-flex;align-items:center;gap:6px;border:0;padding:0;background:transparent;color:inherit;font:inherit;cursor:pointer; }
th[aria-sort="ascending"] .related-metric-sort, th[aria-sort="descending"] .related-metric-sort { color:var(--brand); }
.related-metric-sort:focus-visible { outline:2px solid var(--brand);outline-offset:4px; }
.related-revenue-column{min-width:132px;text-align:right}
.related-revenue-sort{justify-content:flex-end;width:100%}
.related-revenue-heading{display:inline-flex;flex-direction:column;line-height:1.4}
.related-revenue-heading small{margin:0;font-size:10px;font-weight:400}
</style>
