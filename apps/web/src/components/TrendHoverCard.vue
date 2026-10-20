<script setup lang="ts">
import type {MonitorItem} from '../api/types'
import {formatValue as formatDecimal,formatTime} from '../api/format'
import GoodsCover from './GoodsCover.vue'
import TrendPanel from './TrendPanel.vue'
import {safeLink,observationKey} from '../api/monitor'
defineProps<{row:MonitorItem;left:number;top:number}>()
defineEmits<{enter:[];leave:[];preview:[]}>()
</script>
<template><Teleport to="body"><section class="trend-hover" :style="{left:left+'px',top:top+'px'}" aria-label="商品悬停趋势" @mouseenter="$emit('enter')" @mouseleave="$emit('leave')"><div class="hover-object"><GoodsCover :url="row.cover_url" :name="row.name" @preview="$emit('preview')" /><div><strong>{{row.name||row.platform_id}}</strong><p class="muted">¥ {{formatDecimal(row.current_price)}} · 店铺粉丝 {{formatDecimal(row.current_fans)}}</p><p class="muted hover-update"><span>销量更新于 {{formatTime(row.current_observed_at||row.last_success_at)}}</span><a v-if="safeLink(row.url)" :href="safeLink(row.url)" target="_blank" rel="noopener noreferrer" class="text-button">打开小红书商品 ↗</a></p></div></div><TrendPanel :key="row.platform_id" kind="goods" :id="row.platform_id" :refresh-key="observationKey(row)" /></section></Teleport></template>
