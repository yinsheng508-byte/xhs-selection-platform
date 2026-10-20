<script setup lang="ts">
import { ElEmpty } from 'element-plus'
import 'element-plus/es/components/empty/style/css'
defineProps<{ title: string; missing?: boolean }>()
</script>
<template>
  <div class="page-heading"><h1>{{ title }}</h1></div>
  <section class="placeholder-panel"><ElEmpty :description="missing ? '这个页面可能已移动，或链接有误。' : '暂时没有可展示的数据'" :image-size="88" /><RouterLink v-if="missing" to="/" class="home-link">返回数据概览</RouterLink></section>
</template>
