<script setup lang="ts">
import {ref,watch} from 'vue'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import {formatValue,formatQuantity,formatGrowth,formatTime} from '../api/format'
import {fetchStatusLabel,failureLabel} from '../api/monitor'
import type {ObservationPage} from '../api/types'
import QueryState from './QueryState.vue'
import CursorPager from './CursorPager.vue'
const props=defineProps<{base:string}>(),cursor=ref<string>()
watch(()=>props.base,()=>{cursor.value=undefined})
const {data,loading,error,refresh}=useReadonlyQuery<ObservationPage>(()=>({path:props.base+'/observations',params:{cursor:cursor.value,limit:50}}),{autoRefresh:false})
</script>
<template><QueryState :loading="loading" :has-data="!!data" :empty="!data?.items.length" :error="error?.message" @retry="refresh()"><div class="detail-table-scroll"><table class="compact-table"><thead><tr><th>更新时间 / 结果</th><th>累计销量</th><th>期间增长</th><th>预估日增</th></tr></thead><tbody><tr v-for="point in data?.items" :key="point.id"><td>{{formatTime(point.observed_at)}}<small :class="{'failure-text':point.error_code}">{{point.error_code?failureLabel(point.error_code,point.error_message):fetchStatusLabel(point.fetch_status)}}</small></td><td>{{formatQuantity(point.sales_value,point.sales_precision)}}<small v-if="point.sales_precision==='approximate'">页面原文：{{point.sales_text}}</small></td><td>{{formatQuantity(point.delta_value,point.input_precision)}}<small v-if="point.interval_hours">{{formatValue(point.interval_hours)}} 小时内</small></td><td>{{formatGrowth(point.estimated_24h_growth,point.input_precision)}}</td></tr></tbody></table></div></QueryState><CursorPager v-if="data" :page="data" :loading="loading" @page="next=>cursor=next" /></template>
