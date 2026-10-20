<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import { ElButton } from 'element-plus'
import 'element-plus/es/components/button/style/css'
import type { CatalogPage } from '../api/types'
import { formatDecimal } from '../api/format'
const props=defineProps<{page: Pick<CatalogPage,'total_count'|'range_start'|'range_end'|'next_cursor'|'prev_cursor'|'limit'>; loading?: boolean;allowJump?:boolean}>()
const emit=defineEmits<{page:[cursor:string];jump:[page:number]}>()
const totalPages=computed(()=>Math.ceil(Number(props.page.total_count)/props.page.limit))
const currentPage=computed(()=>Number(props.page.range_start)>0?Math.floor((Number(props.page.range_start)-1)/props.page.limit)+1:0)
const target=ref('1')
watch(()=>[currentPage.value,totalPages.value],()=>{target.value=String(currentPage.value||1)},{immediate:true})
const canJump=computed(()=>/^\d+$/.test(target.value)&&Number.isSafeInteger(Number(target.value))&&Number(target.value)>=1&&Number(target.value)<=Math.min(totalPages.value,1000000))
function jump(){if(!props.loading&&canJump.value)emit('jump',Number(target.value))}
</script>
<template><div class="cursor-pager" aria-label="分页">
  <span>共 {{ formatDecimal(page.total_count) }} 条 · 当前 {{ formatDecimal(page.range_start) }}–{{ formatDecimal(page.range_end) }} · 每页 {{ page.limit }} 条</span>
  <div class="pager-actions"><ElButton :disabled="loading || !page.prev_cursor" @click="page.prev_cursor && $emit('page',page.prev_cursor)">上一页</ElButton><ElButton :disabled="loading || !page.next_cursor" @click="page.next_cursor && $emit('page',page.next_cursor)">下一页</ElButton><template v-if="allowJump"><span class="page-position">第 {{currentPage}} / {{formatDecimal(String(totalPages))}} 页</span><form class="page-jump" aria-label="跳页" @submit.prevent="jump"><label>跳至<input v-model="target" type="number" inputmode="numeric" step="1" min="1" :max="Math.min(totalPages,1000000)" :disabled="loading||!totalPages" aria-label="跳转页码" />页</label><ElButton native-type="submit" :disabled="loading||!canJump">跳转</ElButton></form></template></div>
</div></template>
