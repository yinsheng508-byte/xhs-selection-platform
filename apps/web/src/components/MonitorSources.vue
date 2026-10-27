<script setup lang="ts">
import {ref} from 'vue'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import {sourceLabel} from '../api/monitor'
import {formatTime} from '../api/format'
import type {SourcePage} from '../api/types'
import QueryState from './QueryState.vue'
import CursorPager from './CursorPager.vue'
const props=defineProps<{base:string}>(),cursor=ref<string>()
const {data,loading,error,refresh}=useReadonlyQuery<SourcePage>(()=>({path:props.base+'/sources',params:{cursor:cursor.value,limit:50}}),{autoRefresh:false})
</script>
<template><p v-if="data?.source_access==='restricted'" class="muted">内部采集来源仅运营可见；销量与趋势可正常查看。</p><QueryState :loading="loading" :has-data="!!data" :empty="!data?.items.length" :error="error?.message" @retry="refresh()"><div class="detail-table-scroll"><table class="compact-table"><thead><tr><th>来源 / 关键词</th><th>任务 / 引用</th><th>发现时间</th></tr></thead><tbody><tr v-for="row in data?.items" :key="row.id"><td>{{sourceLabel(row.source_type)}}<small>{{row.keyword||'无关键词'}}</small></td><td>{{row.task_id||'—'}}<small>{{row.source_ref}} · {{row.sort_type||'—'}}</small></td><td>{{formatTime(row.hit_at)}}</td></tr></tbody></table></div></QueryState><CursorPager v-if="data" :page="data" :loading="loading" @page="next=>cursor=next" /></template>
