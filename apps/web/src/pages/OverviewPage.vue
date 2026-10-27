<script setup lang="ts">
import {computed,defineAsyncComponent,ref} from 'vue'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import {formatQuantity,formatGrowth,formatTime,formatDecimal,growthDateLabel} from '../api/format'
import type {MonitorItem} from '../api/types'
import {session,type Overview} from '../api/workbench'
import EditionBanner from '../components/EditionBanner.vue'
import {selectEdition} from '../api/edition'
import QueryState from '../components/QueryState.vue'
import WorkbenchIcon from '../components/WorkbenchIcon.vue'
const AddMonitorDialog=defineAsyncComponent(()=>import('../components/AddMonitorDialog.vue'))
const OverviewCharts=defineAsyncComponent(()=>import('../components/OverviewCharts.vue'))
const collected=computed(()=>session.value?.data_mode==='collected')
const adding=ref(false)
const {data,loading,error,lastReadAt,refresh}=useReadonlyQuery<Overview>(()=>({path:'/api/v1/workbench/overview'}),{autoRefresh:false})
const newPolicy=computed(()=>data.value?.calculation_version?.startsWith('monitor-growth-v3'))
const stats=computed(()=>{const s=data.value?.summary;return s?[
 {icon:'goods',label:'本版商品',value:String(s.goods.total??s.goods.active),detail:'查看全部商品 →',path:'/goods',query:{}},
 {icon:'shop',label:'本版店铺',value:String(s.shop.total??s.shop.active),detail:collected.value?'从商品中识别，同店合并 →':'同店合并跟踪，定期更新 →',path:'/shops',query:{}},
 {icon:'update',label:'近24小时已更新',parts:[{label:'商品',value:s.goods.updated_24h,total:s.goods.total??s.goods.active},{label:'店铺',value:s.shop.updated_24h,total:s.shop.total??s.shop.active}],detail:collected.value?'近24小时有采集更新 / 已收录数量':'已更新数量 / 正在跟踪数量',path:'/goods'},
 {icon:'growth',label:newPolicy.value?'本轮日增可用':'已有日增数据',parts:[{label:'商品',value:s.goods.comparable},{label:'店铺',value:s.shop.comparable}],detail:newPolicy.value?'本轮合格整数样本 · 间隔大于6且不超过36小时':'两次有效记录相隔至少6小时',path:'/goods',query:{view:'growth'}},
]:[]})
const boards=[{key:'goods-growth',title:'商品增长榜',path:'/goods'},{key:'shop-growth',title:'店铺增长榜',path:'/shops'}]
function objectLink(path:string,row:MonitorItem){return {path,query:{detail:row.platform_id}}}
</script>
<template>
 <h1 class="sr-only">数据概览</h1>
 <EditionBanner :published-at="data?.published_at" :data-cutoff="data?.data_cutoff" :partial="data?.partial" :scope-changed="data?.scope_changed" @load="selectEdition" />
 <div class="overview-actions"><span class="muted">{{lastReadAt?'上次读取 '+formatTime(lastReadAt):''}}</span><button class="plain-button" :disabled="loading" @click="refresh()"><WorkbenchIcon name="refresh" />刷新</button></div>
 <QueryState compact :loading="loading" :has-data="!!data" :error="error?.message" :last-read-at="lastReadAt" @retry="refresh()">
 <template v-if="data">
  <section class="personal-monitor data-section" aria-label="我的监控"><div class="personal-summary"><div class="personal-heading"><span class="personal-mark"><WorkbenchIcon name="goods" /></span><div><h2>我的监控</h2><p>我添加的商品与店铺</p></div></div><div class="personal-counts"><RouterLink :to="{path:'/goods',query:{view:'mine'}}"><strong>{{formatDecimal(String(data.personal?.goods||0))}}</strong><span>件商品</span><span class="count-arrow">↗</span></RouterLink><RouterLink :to="{path:'/shops',query:{view:'mine'}}"><strong>{{formatDecimal(String(data.personal?.shops||0))}}</strong><span>家店铺</span><span class="count-arrow">↗</span></RouterLink></div><button class="plain-button primary-button" @click="adding=true">＋ 添加监控</button></div></section>
  <div class="stats-strip"><div v-for="stat in stats" :key="stat.label" class="stat"><div class="stat-label"><WorkbenchIcon :name="stat.icon" /><span>{{stat.label}}</span></div><div v-if="stat.parts" class="stat-parts"><RouterLink v-for="part in stat.parts" :key="part.label" :to="{path:part.label==='商品'?'/goods':'/shops',query:stat.query}"><small>{{part.label}}</small><strong>{{formatDecimal(String(part.value))}}<em v-if="'total' in part"> / {{formatDecimal(String(part.total))}}</em></strong></RouterLink></div><RouterLink v-else :to="{path:stat.path,query:stat.query}"><strong>{{formatDecimal(stat.value)}}</strong></RouterLink><small>{{stat.detail}}</small></div></div>
  <div class="opportunity-links"><RouterLink :to="{path:'/goods',query:{view:'low-fan'}}"><span class="opportunity-icon"><WorkbenchIcon name="growth" /></span><div><strong>低粉高销商品</strong><small>{{newPolicy?'本轮正日增 · 商品已售 ≥100 · 新鲜粉丝 <1000':'粉丝 < 1000 · 商品累计销量 ≥ 100 · 已有日增数据'}}</small></div><span class="opportunity-action"><span>查看</span> →</span></RouterLink><RouterLink :to="{path:'/shops',query:{view:'low-fan'}}"><span class="opportunity-icon"><WorkbenchIcon name="growth" /></span><div><strong>低粉高销店铺</strong><small>{{newPolicy?'本轮正日增 · 店铺已售 >1000 · 新鲜粉丝 <1000':'粉丝 < 1000 · 店铺总销量 >1000'}}</small></div><span class="opportunity-action"><span>查看</span> →</span></RouterLink></div>
  <div class="rankings-grid"><section v-for="board in boards" :key="board.key" class="data-section ranking-section" :class="{'ranking-section--empty':!data.rankings[board.key]?.length}"><div class="section-heading"><h2><WorkbenchIcon :name="board.path==='/goods'?'goods':'shop'" />{{board.title}} <small>TOP 20</small></h2><RouterLink :to="{path:board.path,query:{view:'growth'}}">查看全部 →</RouterLink></div><div class="board-table" v-if="data.rankings[board.key]?.length"><table class="compact-table ranking-table"><thead><tr><th>{{board.path==='/goods'?'商品':'店铺'}}</th><th>累计销量</th><th>预估日增</th></tr></thead><tbody><tr v-for="(row,i) in data.rankings[board.key]" :key="row.platform_id"><td><RouterLink :to="objectLink(board.path,row)"><span class="rank-index" :class="{'rank-top':i<3}">{{String(i+1).padStart(2,'0')}}</span><span>{{row.name||row.platform_id}}</span></RouterLink><small>更新于 {{formatTime(row.current_observed_at)}}</small></td><td>{{formatQuantity(row.current_sales,row.sales_precision)}}</td><td class="growth-number">{{formatGrowth(row.estimated_24h_growth,row.input_precision)}}<small v-if="row.growth_is_fallback">{{growthDateLabel(row)}}</small></td></tr></tbody></table></div><p v-if="!data.rankings[board.key]?.length" class="section-empty"><WorkbenchIcon name="growth" /><strong>日增数据积累中</strong><span>{{newPolicy?'本轮还没有合格日增。旧样本和历史累计仍可在列表查看。':'有两次相隔至少6小时的销量记录后，显示增长排名。'}}</span></p><div v-if="data.rankings[board.key]?.length" class="board-footer"><span>已展示 {{data.rankings[board.key]?.length||0}} {{board.path==='/goods'?'件商品':'家店铺'}}</span><span>按预估日增排序</span></div></section></div>
  <OverviewCharts :data="data" />

 </template></QueryState>
 <AddMonitorDialog v-if="adding" @close="adding=false" />
</template>
