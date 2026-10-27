<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import {invalidateTrends,type TrendRange} from '../api/trend'
import type {TrendPage} from '../api/types'
import QueryState from './QueryState.vue'
import {formatTime} from '../api/format'
import WorkbenchIcon from './WorkbenchIcon.vue'
import TrendChart from './TrendChart.vue'
const props=defineProps<{kind:'goods'|'shops';id:string;refreshKey?:string|null;initialRange?:TrendRange}>()
const emit=defineEmits<{range:[range:TrendRange]}>()
const mode=ref<'sales'|'growth'>('sales'),range=ref<TrendRange>(props.initialRange||'7d')
const {data,error,loading,refresh,lastReadAt}=useReadonlyQuery<TrendPage>(()=>({path:`/api/v1/monitoring/${props.kind}/${encodeURIComponent(props.id)}/trend`,params:{range:range.value,granularity:'day'}}),{autoRefresh:false})
const hasRoundedSales=computed(()=>props.kind==='goods'&&data.value?.points.some(point=>
 ['success','partial_success'].includes(point.fetch_status)&&point.sales_precision==='approximate'&&Number(point.sales_value)>=10000))
watch(()=>props.initialRange,value=>{if(value)range.value=value})
watch(()=>props.refreshKey,()=>{invalidateTrends();void refresh()})
function selectRange(value:TrendRange){range.value=value;emit('range',value)}
</script>
<template><div class="trend-panel"><div class="trend-controls"><div class="trend-mode" role="group" aria-label="趋势维度"><button :class="{active:mode==='sales'}" :aria-pressed="mode==='sales'" @click="mode='sales'">累计销量</button><button :class="{active:mode==='growth'}" :aria-pressed="mode==='growth'" @click="mode='growth'">日增变化</button></div><div class="trend-range"><button v-for="r in (['7d','30d'] as const)" :key="r" :aria-pressed="range===r" :class="{active:range===r}" @click="selectRange(r)">{{r==='7d'?'7天':'30天'}}</button></div></div>
  <QueryState :loading="loading" :has-data="!!data" :error="error?.message" @retry="refresh()"><TrendChart v-if="data?.points.length" :points="data.points" :mode="mode" :range="range" :window-end="data.window_end" /><div v-else-if="data" class="chart-empty trend-empty"><WorkbenchIcon name="growth" /><strong>暂无趋势记录</strong><p>可切换更长时段查看；后续销量更新会记录在这里。</p></div></QueryState>
<p v-if="lastReadAt" class="muted">上次读取：{{formatTime(lastReadAt)}}</p><p v-if="hasRoundedSales" class="muted trend-estimate-note" role="note">{{data?.calculation_version?.startsWith('monitor-growth-v3')?'页面概数仅作档位参考，不据此计算精确日增；完整整数也只是页面已售计数。':'销量口径：商品销量显示为 1w+ 及以上时，以 1000 为单位变化；变化情况仅为预估，非真实销量数据。'}}</p><p v-if="error&&lastReadAt" class="muted">读取暂未成功，保留上次趋势数据。</p></div></template>
