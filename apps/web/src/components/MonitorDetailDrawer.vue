<script setup lang="ts">
import {ref,computed,defineAsyncComponent} from 'vue'
import {ElDrawer,ElDialog} from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import 'element-plus/es/components/dialog/style/css'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import type {TrendRange} from '../api/trend'
import type {MonitorDetail} from '../api/types'
import {formatValue as formatDecimal,formatQuantity,formatGrowth,formatTime,formatRatio,formatEstimatedRevenue,growthDateLabel} from '../api/format'
import {safeLink,sourceLabel,reasonLabel,observationKey,fetchStatusLabel,failureLabel} from '../api/monitor'
import {session} from '../api/workbench'
import QueryState from './QueryState.vue'
import StatusBadge from './StatusBadge.vue'
import GoodsCover from './GoodsCover.vue'
import RelatedGoodsSection from './RelatedGoodsSection.vue'
const TrendPanel=defineAsyncComponent(()=>import('./TrendPanel.vue'))
const ObservationHistory=defineAsyncComponent(()=>import('./ObservationHistory.vue'))
const MonitorSources=defineAsyncComponent(()=>import('./MonitorSources.vue'))
const props=defineProps<{kind:'goods'|'shops';id:string;range?:TrendRange}>()
defineEmits<{close:[];range:[range:TrendRange]}>()
const goods=computed(()=>props.kind==='goods')
const base=computed(()=>`/api/v1/monitoring/${props.kind}/${encodeURIComponent(props.id)}`)
const {data,error,loading,refresh}=useReadonlyQuery<MonitorDetail>(()=>({path:base.value}),{autoRefresh:false})
const zoom=ref(false),historyOpen=ref(false),sourcesOpen=ref(false)
const item=computed(()=>data.value?.item)
const errorMessage=computed(()=>error.value?.status===404?'还没有找到这个商品或店铺，它可能尚未加入监控。':error.value?.message)
</script>
<template><ElDrawer :model-value="true" :title="goods?'商品详情':'店铺详情'" size="800px" class="monitor-detail-drawer" append-to-body destroy-on-close @close="$emit('close')">
  <QueryState :loading="loading" :has-data="!!data" :error="errorMessage" @retry="refresh()">
    <template v-if="item">
      <div class="detail-object"><GoodsCover v-if="goods" :url="item.cover_url" :name="item.name" @preview="zoom=true" /><div><h2>{{item.name||(goods?'商品 '+item.platform_id.slice(-8):'店铺 '+item.platform_id.slice(-8))}}</h2><p v-if="goods" class="muted">{{item.category_name||'未分类'}}<span v-if="item.current_price!==null"> · ¥ {{formatDecimal(item.current_price)}}</span></p><a v-if="safeLink(item.url)" :href="safeLink(item.url)" target="_blank" rel="noopener noreferrer" class="text-button">打开小红书{{goods?'商品':'店铺'}} ↗</a></div><StatusBadge :code="item.monitor_status" kind="monitor" /></div>
      <div class="detail-highlights" :class="{'detail-highlights--goods':goods}">
        <div><span>{{goods?'商品累计销量':'店铺总销量'}}</span><strong>{{formatQuantity(item.current_sales,item.sales_precision)}}</strong><small>{{item.sales_precision==='approximate'?'小红书页面显示的概数':item.current_sales===null?'等待取得销量数据':'小红书页面记录的销量'}}</small></div>
        <div><span>预估日增</span><strong :class="item.estimated_24h_growth===null?'metric-missing':'growth-number'">{{formatGrowth(item.estimated_24h_growth,item.input_precision)}}</strong><small>{{item.growth_is_fallback?growthDateLabel(item)+' · 今天采样间隔不足6小时':item.estimated_24h_growth===null?reasonLabel(item.ineligible_reason):'根据两次销量记录折算'}}</small></div>
        <div v-if="goods"><span>销售额日增（预估）</span><strong :class="formatEstimatedRevenue(item.estimated_24h_growth,item.current_price,item.input_precision)==='—'?'metric-missing':'growth-number'">{{formatEstimatedRevenue(item.estimated_24h_growth,item.current_price,item.input_precision)}}</strong><small>{{item.growth_is_fallback?growthDateLabel(item)+' × 当前价格':'商品日增 × 当前价格'}}</small></div>
        <div><span>店铺粉丝</span><strong>{{formatDecimal(item.current_fans)}}</strong><small>{{item.current_fans===null?'粉丝资料待补全':'更新于 '+formatTime(item.fans_observed_at)}}</small></div>
        <div><span>{{goods?'商品粉销比':'店铺粉销比'}}</span><strong>{{formatRatio(item.sales_fans_ratio,item.sales_fans_ratio_precision)}}</strong><small>{{goods?'商品销量 ÷ 店铺粉丝':'店铺总销量 ÷ 店铺粉丝'}}</small></div>
      </div>
      <dl class="detail-meta"><template v-if="goods"><dt>所属店铺</dt><dd><RouterLink v-if="item.seller_id&&(data?.linked_shop_monitored||session?.data_mode==='collected')" :to="{path:'/shops',query:{detail:item.seller_id}}" class="text-button">{{item.shop_name||'查看所属店铺'}} →</RouterLink><span v-else>{{item.shop_name||'店铺资料待补全'}}</span></dd><dt>店铺总销量</dt><dd>{{formatQuantity(item.shop_sales,item.shop_sales_precision)}}</dd><dt>店铺日增</dt><dd>{{formatGrowth(item.shop_growth,item.shop_growth_precision)}}</dd></template><dt>{{item.monitor_status==='collected'?'采集更新于':'销量更新于'}}</dt><dd>{{formatTime(item.current_observed_at||(item.monitor_status==='collected'?item.last_success_at:null))}}</dd><dt>下次更新</dt><dd>{{item.monitor_status==='unavailable'?'已停止自动更新':item.next_scheduled_slot?formatTime(item.next_scheduled_slot):item.monitor_status==='collected'?'尚未开启连续监控':'排期确认中'}}</dd></dl>
      <p v-if="item.last_failure_code" class="query-error" role="status">{{failureLabel(item.last_failure_code,item.last_failure_message)}}<span v-if="item.current_sales!==null">当前显示的是上次取得的数据。</span></p>
      <section class="detail-section"><h3>销量趋势</h3><TrendPanel :key="kind+id" :kind="kind" :id="id" :refresh-key="observationKey(item)" :initial-range="range" @range="$emit('range',$event)" /></section>
      <RelatedGoodsSection v-if="!goods" :id="id" />
      <details class="disclosure" @toggle="historyOpen=($event.target as HTMLDetailsElement).open"><summary>查看历次更新记录</summary><ObservationHistory v-if="historyOpen" :base="base" /></details>
      <details class="disclosure"><summary>数据说明与更新安排</summary><p class="muted">预估日增 = 两次销量的实际增长 ÷ 间隔小时数 × 24。它用于比较增长速度，不代表平台公布的昨日销量。</p><dl>
        <template v-if="item.growth_is_fallback"><dt>当前日增展示</dt><dd>{{growthDateLabel(item)}}；以下是本次采样比较，间隔不足6小时，未用于本次日增展示。</dd></template>
        <dt>本次累计销量</dt><dd>{{formatQuantity(item.current_sales,item.sales_precision)}}<span v-if="item.sales_text"> · 页面原文：{{item.sales_text}}</span></dd>
        <dt>上次累计销量</dt><dd>{{formatQuantity(item.previous_value,item.input_precision)}}</dd>
        <dt>两次之间增长</dt><dd>{{formatQuantity(item.delta_value,item.input_precision)}}<span v-if="item.interval_hours"> · 相隔 {{formatDecimal(item.interval_hours)}} 小时</span></dd>
        <dt>比较时间</dt><dd>{{formatTime(item.previous_observed_at)}} → {{formatTime(item.current_observed_at)}}</dd>
        <template v-if="goods"><dt>价格采样时间</dt><dd>{{formatTime(item.price_observed_at)}} · 展示价格不代表历史实付</dd><dt>店铺销量采样时间</dt><dd>{{formatTime(item.shop_observed_at)}}</dd></template>
        <template v-if="item.metric_context?.seven_day"><dt>七日实际比较</dt><dd>{{formatTime((item.metric_context.seven_day as any)?.start?.observed_at)}} → {{formatTime((item.metric_context.seven_day as any)?.end?.observed_at)}} · {{(item.metric_context.seven_day as any)?.interval_hours?formatDecimal((item.metric_context.seven_day as any).interval_hours)+' 小时':'待积累'}}</dd></template><dt>日增数据</dt><dd>{{item.growth_is_fallback?growthDateLabel(item):item.estimated_24h_growth===null?reasonLabel(item.ineligible_reason):'已取得两次可比较的销量记录'}}</dd>
        <dt>粉丝资料来自</dt><dd>{{item.fans_source?sourceLabel(item.fans_source):'等待补全'}}</dd>
        <dt>开始跟踪</dt><dd>{{formatTime(item.created_at)}} · {{sourceLabel(item.add_source)}}</dd>
        <dt>最近读取结果</dt><dd>{{fetchStatusLabel(item.latest_fetch_status)}} · {{formatTime(item.latest_observed_at)}}</dd>
        <template v-if="item.next_retry_at"><dt>下次尝试</dt><dd>{{formatTime(item.next_retry_at)}}</dd></template>
      </dl><p class="muted">“约”表示小红书显示的是概数；“—”表示暂时没有数据。粉丝和销量可能在不同时间更新。每日北京时间{{String(session?.schedule_hour??0).padStart(2,'0')}}:00更新监控列表；未加入的目录商品不参与。新链接先补全资料。</p></details>
      <details v-if="session?.account.role==='operator'" class="disclosure" @toggle="sourcesOpen=($event.target as HTMLDetailsElement).open"><summary>运营信息：来源与计算记录</summary><dl><dt>对象编号</dt><dd>{{item.platform_id}}</dd><dt>输入记录</dt><dd>{{item.previous_observation_id||'—'}} → {{item.current_observation_id||'—'}}</dd><dt>计算版本</dt><dd>{{item.calculation_version||'—'}}</dd><dt>加入来源任务</dt><dd>{{item.source_task_id||'—'}}</dd><dt>加入理由</dt><dd>{{item.add_reason||'—'}}</dd></dl><MonitorSources v-if="sourcesOpen" :base="base" /></details>
    </template>
  </QueryState>
  <ElDialog v-model="zoom" title="商品主图" width="600px" append-to-body><img v-if="item?.cover_url" class="cover-preview" :src="item.cover_url" :alt="item.name||'商品主图'" /></ElDialog>
</ElDrawer></template>
