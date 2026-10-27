<script setup lang="ts">
import {computed,onMounted,onBeforeUnmount,ref} from 'vue'
import {get} from '../api/request'
import {pinnedDataset} from '../api/edition'
import {formatTime} from '../api/format'
const props=defineProps<{publishedAt?:string|null;dataCutoff?:string|null;partial?:boolean;scopeChanged?:boolean}>()
const emit=defineEmits<{load:[id:string]}>()
const latest=ref<{dataset_id:string|null;status:string}|null>(null)
const hasNew=computed(()=>latest.value?.dataset_id&&latest.value.dataset_id!==pinnedDataset.value)
async function check(){if(document.hidden)return;try{latest.value=await get('/api/v1/workbench/dataset')}catch{/* Keep the current valid edition. */}}
let timer:ReturnType<typeof setInterval>|undefined
onMounted(()=>{void check();timer=setInterval(check,300000)})
onBeforeUnmount(()=>clearInterval(timer))
</script>
<template><div class="edition-banner" role="status"><span>{{publishedAt?'本版发布于 '+formatTime(publishedAt):'正在读取已发布数据'}} · 后台定期更新</span><span v-if="dataCutoff&&Date.now()-Date.parse(dataCutoff)>36*3600000">本版数据已超过36小时，仅作历史参考</span><span v-if="partial">本版含未更新或待计算数据，请查看各项采样时间</span><span v-if="scopeChanged">部分资料已撤回，数量按当前权限显示</span><span v-if="latest?.status==='unchanged'">本轮没有新增结果，保留上一有效版</span><span v-if="latest?.status==='delayed'">本轮更新延迟，当前显示上一有效版</span><button v-if="hasNew" class="text-button" @click="emit('load',latest!.dataset_id!)">有新版，点击加载</button><button v-else-if="latest?.dataset_id&&!pinnedDataset" class="text-button" @click="emit('load',latest.dataset_id)">加载已发布数据</button></div></template>
<style scoped>.edition-banner{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;color:var(--text-muted,#64748b);font-size:12px;padding:8px 0 12px;line-height:1.7}.edition-banner button{margin-left:auto}@media(max-width:480px){.edition-banner button{margin-left:0}}</style>
