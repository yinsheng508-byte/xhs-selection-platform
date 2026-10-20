<script setup lang="ts">
import { computed } from 'vue'
import { ElTag } from 'element-plus'
import 'element-plus/es/components/tag/style/css'
const props=defineProps<{code: string | null | undefined; kind: 'entity'|'qualification'|'task'|'monitor'|'runtime'}>()
const labels: Record<string, Record<string,string>>={
  entity:{active:'有效',deleted:'已删除'}, qualification:{qualified:'已达标',pending_sales:'待补销量'},
  task:{pending:'等待执行',leased:'已领取',running:'执行中',paused:'已暂停',retry_wait:'等待重试',partial_completed:'部分完成',completed:'已完成',failed:'失败',cancelled:'已取消'},
  monitor:{collected:'已收录',active:'监控中',paused:'已暂停',removed:'已移除',unavailable:'不可用'},
  runtime:{ok:'正常',missing:'暂无状态',unbound:'未绑定',identity_mismatch:'身份不符',busy:'读取繁忙',unreadable:'无法读取',schema_unsupported:'版本不支持',corrupt:'无法解析'},
}
const label=computed(()=>{ const domain=labels[props.kind]; const code=props.code??''; return Object.hasOwn(domain,code)?domain[code]:'未知状态' })
const tone=computed(() => props.code==='failed'||props.code==='unavailable'||props.code==='corrupt' ? 'danger' : props.code==='ok'||props.code==='completed' ? 'success' : 'info')
</script>
<template><ElTag :class="['status-badge','status-'+kind+'-'+code]" :type="tone" effect="plain" size="small">{{ label }}</ElTag></template>
