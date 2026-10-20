<script setup lang="ts">
import { ElButton, ElEmpty } from 'element-plus'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/empty/style/css'
import { formatTime } from '../api/format'
defineProps<{compact?:boolean; loading?:boolean; hasData?:boolean; empty?:boolean; error?:string|null; lastReadAt?:string|null; emptyKind?:'favorites'|'empty'|'filtered'|'cursor'|'unconnected'}>()
defineEmits<{retry:[]; first:[]}>()
const descriptions={favorites:'还没有关注的商品或店铺',empty:'这里还没有数据',filtered:'暂时没有符合条件的结果',cursor:'已经看到最后一页了',unconnected:'暂时没有可展示的数据'}
</script>
<template>
  <div v-if="error" class="query-error" role="alert"><span>{{ error }}<small v-if="hasData">下面保留上次显示的数据。</small></span><ElButton size="small" @click="$emit('retry')">重试</ElButton></div>
  <div v-if="loading && !hasData" class="query-loading" role="status">正在读取数据…</div>
  <template v-else-if="hasData">
    <p v-if="compact && loading" class="refresh-note refresh-feedback" role="status">正在更新数据…</p>
    <p v-if="!compact && (loading || lastReadAt)" class="refresh-note" aria-live="polite">{{ loading ? '正在刷新…' : `页面刷新于 ${formatTime(lastReadAt)}` }}</p>
    <ElEmpty v-if="empty" :description="descriptions[emptyKind??'empty']" :image-size="64"><ElButton v-if="emptyKind==='cursor'" @click="$emit('first')">回到第一页</ElButton><slot v-else name="empty" /></ElEmpty>
    <slot v-else />
  </template>
  <ElEmpty v-else-if="!error" :description="descriptions[emptyKind??'unconnected']" :image-size="72" />
</template>
