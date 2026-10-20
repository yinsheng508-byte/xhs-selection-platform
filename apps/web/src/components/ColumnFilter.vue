<script setup lang="ts">
import {computed,reactive,ref,watch} from 'vue'
import {ElPopover,ElSelect,ElOption} from 'element-plus'
import 'element-plus/es/components/popover/style/css'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/option/style/css'
import type {Dimension} from '../api/monitorDimensions'
import {dimensionActive} from '../api/monitorDimensions'
import {parseQueryState} from '../api/queryState'
const props=defineProps<{dimensions:Dimension[];query:Record<string,string>;column?:Dimension;categories:Array<{id:string;name:string}>}>()
const emit=defineEmits<{apply:[patch:Record<string,string>]}>()
const open=ref(false),selected=ref(props.dimensions[0]?.key||''),error=ref(''),draft=reactive<Record<string,string>>({})
const dimension=computed(()=>props.column||props.dimensions.find(d=>d.key===selected.value)||props.dimensions[0]!)
const active=computed(()=>props.column?dimensionActive(props.column,props.query):props.dimensions.some(d=>dimensionActive(d,props.query)))
function restore(){error.value='';for(const field of dimension.value.fields){const value=props.query[field]||'';draft[field]=dimension.value.type==='time'&&value?localDate(value):value}}
function localDate(value:string){const date=new Date(value);return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}T${String(date.getHours()).padStart(2,'0')}:${String(date.getMinutes()).padStart(2,'0')}`}
watch([open,dimension,()=>props.query],restore,{immediate:true})
function decimalUnits(value:string){const [whole,fraction='']=value.split('.');return BigInt(whole!)*100000000n+BigInt(fraction.padEnd(8,'0'))}
function apply(){
 const d=dimension.value,patch:Record<string,string>={}
 for(const field of d.fields){const value=(draft[field]||'').trim();patch[field]=value&&d.type==='time'?new Date(value).toISOString():value}
 if(d.type==='number'){
   for(const field of d.fields){const value=patch[field]!;if(value&&!parseQueryState({[field]:value})[field]){error.value=d.integer?'请输入有效的非负整数':'请输入有效的非负数值';return}}
   const [low,high]=d.fields.map(f=>patch[f]);if(low&&high&&(d.integer?BigInt(low)>BigInt(high):decimalUnits(low)>decimalUnits(high))){error.value='最小值不能大于最大值';return}
 }
 if(d.type==='time'&&patch[d.fields[0]!]&&patch[d.fields[1]!]&&Date.parse(patch[d.fields[0]!]!)>Date.parse(patch[d.fields[1]!]!)){error.value='开始时间不能晚于结束时间';return}
 emit('apply',patch);open.value=false
}
function clear(){emit('apply',Object.fromEntries(dimension.value.fields.map(f=>[f,''])));open.value=false}
</script>
<template><ElPopover v-model:visible="open" trigger="click" :width="280" placement="bottom" popper-class="workbench-filter-panel" :teleported="true"><template #reference><button type="button" :class="column?'column-filter-trigger':'plain-button dimension-filter-trigger'" :aria-label="column?`筛选${column.label}`:'数据筛选'" :aria-pressed="active" @click.stop><svg width="13" height="13" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M3 5h14M6 10h8M9 15h2" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" /></svg><template v-if="!column">数据筛选<span v-if="active" class="filter-dot" /></template></button></template>
 <form class="column-filter-form" @submit.prevent="apply" @click.stop>
  <strong v-if="column">筛选{{dimension.label}}</strong><div v-else class="filter-field">筛选维度<ElSelect :teleported="false" v-model="selected" aria-label="筛选维度" popper-class="workbench-sort-menu" :fit-input-width="false"><ElOption v-for="d in dimensions" :key="d.key" :value="d.key" :label="d.label+(dimensionActive(d,query)?' · 已筛选':'')" /></ElSelect></div>
  <label v-if="dimension.type==='text'">包含关键词<input v-model="draft[dimension.fields[0]!]" maxlength="256" placeholder="输入关键词" /></label>
  <template v-else-if="dimension.type==='number'"><div class="range-inputs"><label>最小值<input v-model="draft[dimension.fields[0]!]" :inputmode="dimension.integer?'numeric':'decimal'" maxlength="40" placeholder="不限" /></label><span>—</span><label>最大值<input v-model="draft[dimension.fields[1]!]" :inputmode="dimension.integer?'numeric':'decimal'" maxlength="40" placeholder="不限" /></label></div><small class="muted" v-if="dimension.key.includes('growth')">按预估24小时增长筛选</small></template>
  <div v-else-if="dimension.type==='category'" class="filter-field">商品分类<ElSelect :teleported="false" v-model="draft.category" aria-label="商品分类" popper-class="workbench-sort-menu"><ElOption value="" label="全部" /><ElOption value="none" label="未分类" /><ElOption v-for="c in categories" :key="c.id" :value="c.id" :label="c.name" /></ElSelect></div>
  <div v-else-if="dimension.type==='status'" class="filter-field">监控状态<ElSelect :teleported="false" v-model="draft.monitor_status" aria-label="监控状态" popper-class="workbench-sort-menu"><ElOption value="" label="全部" /><ElOption value="collected" label="已收录" /><ElOption value="active" label="监控中" /><ElOption value="paused" label="已暂停" /><ElOption value="unavailable" label="不可用" /><ElOption value="removed" label="已移除" /></ElSelect></div>
  <template v-else-if="dimension.type==='time'"><label>开始时间<input type="datetime-local" v-model="draft.success_from" /></label><label>结束时间<input type="datetime-local" v-model="draft.success_to" /></label></template>
  <p v-if="error" role="alert" class="failure-text">{{error}}</p><div class="column-filter-actions"><button type="button" class="text-button" @click="clear">清除此项</button><button type="submit" class="plain-button primary-button">应用</button></div>
 </form>
</ElPopover></template>
