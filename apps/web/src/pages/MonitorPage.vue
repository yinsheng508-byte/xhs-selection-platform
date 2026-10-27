<script setup lang="ts">
import { computed, reactive, ref,watch,onBeforeUnmount,onMounted,defineAsyncComponent } from 'vue'
import { ElDialog, ElSelect, ElOption } from 'element-plus'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/option/style/css'
import 'element-plus/es/components/dialog/style/css'
import { useUrlQuery } from '../api/queryState'
import { useReadonlyQuery } from '../api/useReadonlyQuery'
import { formatValue as formatDecimal,formatQuantity,formatGrowth,formatTime,formatRatio,formatEstimatedRevenue ,growthDateLabel,salesPeriodLabel} from '../api/format'
import { reasonLabel,safeLink,failureLabel } from '../api/monitor'
import type { MonitorPage as Page,MonitorItem } from '../api/types'
import EditionBanner from '../components/EditionBanner.vue'
import SubmissionInbox from '../components/SubmissionInbox.vue'
import {selectEdition} from '../api/edition'
import QueryState from '../components/QueryState.vue'
import ReadonlyTable from '../components/ReadonlyTable.vue'
import CursorPager from '../components/CursorPager.vue'
import StatusBadge from '../components/StatusBadge.vue'
import GoodsCover from '../components/GoodsCover.vue'
import WorkbenchIcon from '../components/WorkbenchIcon.vue'
import ColumnFilter from '../components/ColumnFilter.vue'
import {monitorDimensions,dimensionActive,type Dimension} from '../api/monitorDimensions'
import MonitorMobileList from '../components/MonitorMobileList.vue'
const adding=ref(false)
const AddMonitorDialog=defineAsyncComponent(()=>import('../components/AddMonitorDialog.vue'))
import {get} from '../api/request'
const TrendHoverCard=defineAsyncComponent(()=>import('../components/TrendHoverCard.vue'))
const MonitorDetailDrawer=defineAsyncComponent(()=>import('../components/MonitorDetailDrawer.vue'))
import {session,toggleFavorite} from '../api/workbench'
import {friendlyError} from '../api/ux'
import {invalidateTrends,type TrendRange} from '../api/trend'
const props=defineProps<{kind:'goods'|'shops'}>()
const collected=computed(()=>session.value?.data_mode==='collected')
const goods=computed(()=>props.kind==='goods')
const weekly=computed(()=>state.value.view==='sales-7d')
const {state,update,refresh:resetCursor}=useUrlQuery()
const params=computed(()=>{const {detail,range,category,...query}=state.value;return {...query,...(goods.value&&category?{category}:{}),limit:50}})
const {data,loading,error,lastReadAt,refresh}=useReadonlyQuery<Page>(()=>({path:`/api/v1/monitoring/${props.kind}`,params:params.value}),{onRefresh:refreshPage,autoRefresh:false})
const policyVersion=ref('')
watch(()=>data.value?.calculation_version,value=>{if(value)policyVersion.value=value},{immediate:true})
const newPolicy=computed(()=>policyVersion.value.startsWith('monitor-growth-v3'))
const form=reactive({text:''})
watch(state,()=>{form.text=state.value.text||''},{immediate:true})
function applyFilters(){update({text:form.text})}
const rankingExplanation=computed(()=>{
 if(state.value.view==='low-fan')return newPolicy.value?(state.value.activity_scope==='historical'?'历史参考 · 当时粉丝与页面已售计数':'本轮整数样本 · 正日增 · 36小时内粉丝')+(goods.value?' · 商品已售 ≥100':' · 店铺已售 >1,000')+' · 粉丝 <1,000':goods.value?'店铺粉丝 <1,000 · 商品销量 ≥100 · 日增可用':'店铺粉丝 <1,000 · 店铺总销量 >1,000 · 精确销量'
 if(state.value.view==='growth')return '监控中 · 日增可用（按24小时折算）'
 if(weekly.value)return newPolicy.value?'近7天观测增长 · 实际间隔156—180小时 · 同来源整数':'最近7个自然日首尾有有效销量 · 第7天减第1天'
 if(state.value.view==='mine')return goods.value?'本人添加的商品':'本人添加的店铺及商品所属店铺'
 return ''
})
const views=computed(()=>[{key:'all',label:'全部数据'},{key:'growth',label:'日增销量榜'},{key:'low-fan',label:'低粉高销'},{key:'sales-7d',label:'7天销量榜'},{key:'mine',label:'我的监控'},{key:'favorites',label:'我的关注'}])
const categories=ref<Array<{id:string;name:string}>>([])
onMounted(async()=>{try{const result=await get<{items:Array<{id:string;name:string}>}>('/api/v1/product-categories');categories.value=result.items}catch{/* Column filters remain usable without categories. */}})
const dimensions=computed(()=>monitorDimensions(goods.value))
const tableRows=computed<Array<MonitorItem&{estimated_daily_revenue?:string}>>(()=>data.value?.items||[])
type MonitorColumn={key:keyof MonitorItem|'estimated_daily_revenue';label:string;minWidth?:number;width?:number;align?:'left'|'right';sortable?:boolean;fixed?:'left'}
const columns=computed(()=>dimensions.value.flatMap<MonitorColumn>(d=>{
 const column={...d,sortable:true,...(d.key==='name'?{fixed:'left' as const}:{})}
 if(weekly.value&&d.key==='current_sales')return [column,{key:'seven_day_sales' as const,label:newPolicy.value?'近7天观测增长':'近7天销量',minWidth:190,align:'right' as const,sortable:true}]
 return goods.value&&d.key==='estimated_24h_growth'
  ?[column,{key:'estimated_daily_revenue' as const,label:'销售额日增（预估）',width:146,minWidth:146,align:'right' as const,sortable:true}]
  :[column]
}))
const sortOptions=computed(()=>[{key:'created_at',label:'加入监控时间'},...columns.value])
const sort=computed(()=>({prop:state.value.sort_by||(weekly.value?'seven_day_sales':collected.value&&(!state.value.view||state.value.view==='all')?'current_sales':state.value.view==='low-fan'&&!goods.value?'current_sales':state.value.view==='growth'||state.value.view==='low-fan'?'estimated_24h_growth':'created_at'),order:state.value.sort_direction==='asc'?'ascending' as const:'descending' as const}))
function sortTable(prop:string,order:'ascending'|'descending'|null){if(prop)update({sort_by:prop,sort_direction:order==='ascending'?'asc':'desc'})}
const filterCount=computed(()=>dimensions.value.filter(d=>dimensionActive(d,state.value)).length+(state.value.text?1:0))
const filtered=computed(()=>filterCount.value>0)
function filterSummary(d:Dimension){
 const values=d.fields.map(f=>state.value[f]||'')
 if(d.type==='number')return d.label+' '+(values[0]&&values[1]?`${formatDecimal(values[0])} – ${formatDecimal(values[1])}`:values[0]?`≥ ${formatDecimal(values[0])}`:`≤ ${formatDecimal(values[1])}`)
 if(d.type==='category')return '分类：'+(values[0]==='none'?'未分类':categories.value.find(c=>c.id===values[0])?.name||'已选择')
 if(d.type==='status')return ({collected:'已收录',active:'监控中',paused:'已暂停',unavailable:'不可用',removed:'已移除'} as Record<string,string>)[values[0]!]||d.label
 if(d.type==='time')return d.label+'：'+values.filter(Boolean).map(v=>formatTime(v)).join(' 至 ')
 return d.label+'：'+values[0]
}
function clearFilters(){update(Object.fromEntries(['text','sales_precision',...dimensions.value.flatMap(d=>d.fields)].map(f=>[f,''])))}
const favoriteBusy=ref(new Set<string>()),favoriteError=ref('')
async function favorite(row:MonitorItem){
 if(favoriteBusy.value.has(row.platform_id))return
 favoriteBusy.value.add(row.platform_id);favoriteError.value=''
 try{const result=await toggleFavorite(props.kind,row);row.is_favorite=result.is_favorite;if(state.value.view==='favorites')await refresh()}
 catch(e){favoriteError.value=friendlyError(e,'收藏没有保存，请稍后重试。')}
 finally{favoriteBusy.value.delete(row.platform_id)}
}
const preview=ref<MonitorItem|null>(null)
const hovered=ref<MonitorItem|null>(null),position=ref({left:0,top:0})
let openTimer:ReturnType<typeof setTimeout>|undefined,closeTimer:ReturnType<typeof setTimeout>|undefined
function clearHover(){clearTimeout(openTimer);clearTimeout(closeTimer);hovered.value=null}
function holdHover(){clearTimeout(closeTimer)}
function queueHover(row:MonitorItem,event:MouseEvent){if(!goods.value||!window.matchMedia('(hover: hover) and (pointer: fine)').matches)return;clearTimeout(openTimer);holdHover();if(hovered.value?.platform_id===row.platform_id)return;hovered.value=null;const box=(event.currentTarget as HTMLElement).getBoundingClientRect();position.value={left:Math.max(12,Math.min(box.right+12,window.innerWidth-612)),top:Math.max(12,Math.min(box.top,window.innerHeight-570))};openTimer=setTimeout(()=>hovered.value=row,300)}
function leaveHover(){clearTimeout(openTimer);clearTimeout(closeTimer);closeTimer=setTimeout(()=>hovered.value=null,300)}
function detail(row:MonitorItem){clearHover();update({detail:row.platform_id},false)}
function zoom(row:MonitorItem){clearHover();preview.value=row}
function refreshPage(){invalidateTrends()}
function loadEdition(id:string){const page=Math.max(1,Math.ceil(Number(data.value?.range_start||1)/50));update({page:String(page),cursor:''},false);selectEdition(id);invalidateTrends()}

watch(()=>[props.kind,JSON.stringify(params.value)],clearHover)
watch(data,page=>{if(hovered.value&&page){const row=page.items.find(x=>x.platform_id===hovered.value?.platform_id);hovered.value=row||null}})
watch(()=>props.kind,()=>{preview.value=null;adding.value=false})
onBeforeUnmount(clearHover)
</script>
<template>
  <h1 class="sr-only">{{goods?'商品监控':'店铺监控'}}</h1>
  <EditionBanner :published-at="data?.published_at" :data-cutoff="data?.data_cutoff" :partial="data?.partial" :scope-changed="data?.scope_changed" @load="loadEdition" />
  <SubmissionInbox v-if="state.view==='mine'" :kind="goods?'goods':'shop'" />
  <div class="view-tabs"><button v-for="view in views" :key="view.key" :aria-pressed="(state.view||'all')===view.key" :class="{active:(state.view||'all')===view.key}" @click="update({view:view.key,sort_by:'',sort_direction:'desc'})">{{view.label}}</button></div>
  <div v-if="state.view==='low-fan'&&newPolicy" class="view-tabs" aria-label="低粉高销范围"><button :aria-pressed="state.activity_scope!=='historical'" :class="{active:state.activity_scope!=='historical'}" @click="update({activity_scope:'recent',sort_by:''})">近期动销</button><button :aria-pressed="state.activity_scope==='historical'" :class="{active:state.activity_scope==='historical'}" @click="update({activity_scope:'historical',sort_by:'current_sales'})">历史累计</button></div>
  <div class="table-toolbar compact-toolbar">
    <form class="inline-search" role="search" @submit.prevent="applyFilters"><WorkbenchIcon name="search" /><input v-model="form.text" :aria-label="goods?'搜索商品或店铺':'搜索店铺'" maxlength="256" :placeholder="goods?'搜索商品 / 店铺':'搜索店铺'" /><button v-if="form.text" type="button" class="search-clear" aria-label="清空搜索" @click="form.text='';update({text:''})">×</button><button class="text-button" type="submit">搜索</button></form>
    <span class="result-count" v-if="data">{{formatDecimal(data.total_count)}} {{goods?'件商品':'家店铺'}}</span>
    <p v-if="rankingExplanation" class="ranking-explanation" role="note"><span class="ranking-separator" aria-hidden="true">·</span><span>{{rankingExplanation}}</span></p>
    <div class="table-tools"><ColumnFilter :dimensions="dimensions" :query="state" :categories="categories" @apply="update($event)" /><div class="sort-controls"><ElSelect class="sort-select" aria-label="排序方式" :model-value="sort.prop" popper-class="workbench-sort-menu" :fit-input-width="false" @change="value=>update({sort_by:String(value)})"><ElOption v-for="o in sortOptions" :key="o.key" :value="o.key" :label="o.label" /></ElSelect><button class="text-button sort-direction" aria-label="切换排序方向" @click="update({sort_direction:state.sort_direction==='asc'?'desc':'asc'})"><span>{{state.sort_direction==='asc'?'↑':'↓'}}</span><span class="sort-direction-label">{{state.sort_direction==='asc'?'升序':'降序'}}</span></button></div><button class="plain-button refresh-compact" :disabled="loading" :title="lastReadAt?'更新于 '+formatTime(lastReadAt):'刷新数据'" aria-label="刷新数据" @click="refresh()"><WorkbenchIcon name="refresh" /></button><button class="plain-button primary-button" @click="adding=true">＋ 我的监控</button></div>
  </div>
  <p v-if="favoriteError" class="favorite-error failure-text" role="alert">{{favoriteError}}</p>
  <div v-if="filterCount" class="active-filters"><span>已筛选</span><button v-for="d in dimensions.filter(d=>dimensionActive(d,state))" :key="d.key" @click="update(Object.fromEntries(d.fields.map(f=>[f,''])))">{{filterSummary(d)}} ×</button><button v-if="state.text" @click="update({text:''})">关键词：{{state.text}} ×</button><button class="text-button" @click="clearFilters">清空</button></div>
  <QueryState compact :loading="loading" :has-data="!!data" :empty="!data?.items.length" :empty-kind="state.cursor?'cursor':state.view==='favorites'&&!filtered?'favorites':filtered||weekly||state.view==='growth'||state.view==='low-fan'||state.view==='favorites'?'filtered':'empty'" :error="error?.message" :last-read-at="lastReadAt" @retry="refresh()" @first="resetCursor()"><template #empty><p>{{state.view==='favorites'&&!filtered?'在名称下方点击收藏，喜欢的商品或店铺会保存在这里。':weekly?(newPolicy?'需要相隔156—180小时的同来源整数记录；缺少合格端点时等待积累，不用手机历史补齐。':'最近7个自然日的第1天和第7天都需要有有效销量记录；中间缺记录不影响入榜，首尾缺记录暂不计入榜单。'):state.view==='growth'?'日增数据需要两次间隔超过6小时的有效记录。':state.view==='low-fan'?'暂时没有满足粉丝和销量条件的结果。':filtered?'试试减少筛选条件，或换个关键词。':'添加第一个商品或店铺，开始持续跟踪。'}}</p><button v-if="filtered" class="plain-button" @click="clearFilters">重置筛选</button><button v-else-if="!state.cursor&&(!state.view||state.view==='all')" class="plain-button primary-button" @click="adding=true">添加商品 / 店铺</button></template>
    <MonitorMobileList v-if="data" :rows="data.items" :kind="kind" :show-seven-day="weekly" @detail="detail" @preview="zoom" @favorite="favorite" :favorite-busy="favoriteBusy" />
    <ReadonlyTable v-if="data" class="desktop-monitor-table" :class="{'goods-monitor-table':goods}" :rows="tableRows" row-key="platform_id" :columns="columns" :sort="sort" :max-height="'max(320px, calc(100dvh - var(--monitor-chrome, 285px)))'" @sort="sortTable">
      <template #name="{row}"><div class="object-cell" @mouseenter="queueHover(row,$event)" @mouseleave="leaveHover()"><GoodsCover v-if="goods" :url="row.cover_url" :name="row.name" @preview="zoom(row)" /><div class="object-copy"><button class="object-title" :title="row.name||row.platform_id" @click="detail(row)">{{row.name||row.platform_id}}</button><div class="object-links"><button class="favorite-button" :class="{selected:row.is_favorite}" :aria-pressed="row.is_favorite" :disabled="favoriteBusy.has(row.platform_id)" :aria-label="(row.is_favorite?'取消收藏':'收藏')+(row.name||row.platform_id)" @click="favorite(row)"><WorkbenchIcon name="star" />{{row.is_favorite?'已收藏':'收藏'}}</button><button class="text-button" @click="detail(row)">查看趋势</button><a v-if="safeLink(row.url)" :href="safeLink(row.url)" target="_blank" rel="noopener noreferrer" class="subtle-link" @click="clearHover()">小红书原页 ↗</a></div></div></div></template>
      <template v-for="d in dimensions" :key="d.key" #[`header-${d.key}`]><span>{{d.label}}</span><ColumnFilter :column="d" :dimensions="dimensions" :query="state" :categories="categories" @apply="update($event)" /></template>
      <template #category_name="{row}"><span class="category-label">{{row.category_name||'未分类'}}</span></template>
      <template #shop_name="{row}"><RouterLink v-if="row.seller_id" :to="{path:'/shops',query:{detail:row.seller_id}}" class="shop-cell-link" :title="row.shop_name||row.seller_id">{{row.shop_name||row.seller_id}}</RouterLink><span v-else>—</span></template>
      <template #shop_sales="{row}"><span :title="row.shop_observed_at?'店铺记录于 '+formatTime(row.shop_observed_at):'暂无店铺销量记录'">{{formatQuantity(row.shop_sales,row.shop_sales_precision)}}</span></template>
      <template #shop_growth="{row}"><span :class="row.shop_growth===null?'metric-missing':'growth-number'" :title="row.shop_observed_at?'店铺记录于 '+formatTime(row.shop_observed_at):'暂无店铺日增记录'">{{formatGrowth(row.shop_growth,row.shop_growth_precision)}}</span></template>
      <template #last_success_at="{row}"><time v-if="row.current_observed_at" class="update-time" :datetime="row.current_observed_at" :title="'销量采样于 '+formatTime(row.current_observed_at)">{{formatTime(row.current_observed_at).split(' ')[0]}}<small>{{formatTime(row.current_observed_at).split(' ')[1]}}</small></time><span v-else class="update-time">等待有效采样</span></template>
      <template #sales_fans_ratio="{row}"><span :title="goods?'商品销量 ÷ 店铺粉丝数':'店铺总销量 ÷ 店铺粉丝数'">{{formatRatio(row.sales_fans_ratio,row.sales_fans_ratio_precision)}}</span></template>
      <template #current_fans="{row}"><span :title="row.fans_observed_at?'粉丝记录于 '+formatTime(row.fans_observed_at):''">{{formatDecimal(row.current_fans)}}</span></template>
      <template #current_price="{row}"><span class="price-value">{{row.current_price===null?'—':'¥ '+formatDecimal(row.current_price)}}</span></template>
      <template #current_sales="{row}"><span @mouseenter="queueHover(row,$event)" @mouseleave="leaveHover()">{{formatQuantity(row.current_sales,row.sales_precision)}}</span></template>
      <template #estimated_24h_growth="{row}"><span :class="row.estimated_24h_growth===null?'metric-missing':'growth-number'">{{formatGrowth(row.estimated_24h_growth,row.input_precision)}}</span><small v-if="row.growth_is_fallback" class="cell-note" :title="'今天采样间隔不足6小时，展示昨天的有效日增'">{{growthDateLabel(row)}}</small><small v-if="row.metric_context?.current_qualified===false&&row.estimated_24h_growth!==null" class="cell-note" :title="formatTime(row.growth_observed_at)">本轮未更新</small><small v-if="row.estimated_24h_growth===null" class="cell-note" :title="reasonLabel(row.ineligible_reason)">待积累</small></template>
      <template #header-estimated_daily_revenue><span class="revenue-column-heading">销售额日增<small>（预估）</small></span></template>
      <template #estimated_daily_revenue="{row}"><span :class="formatEstimatedRevenue(row.estimated_24h_growth,row.current_price,row.input_precision)==='—'?'metric-missing':'growth-number'" title="商品日增 × 当前价格">{{formatEstimatedRevenue(row.estimated_24h_growth,row.current_price,row.input_precision)}}</span><small v-if="row.growth_is_fallback" class="cell-note">{{growthDateLabel(row)}}</small></template>
      <template #seven_day_sales="{row}"><span class="growth-number">{{formatQuantity(row.seven_day_sales,row.seven_day_precision)}}</span><small class="cell-note">{{salesPeriodLabel(row)}}</small></template>
      <template #monitor_status="{row}"><StatusBadge :code="row.monitor_status" kind="monitor" /><small v-if="row.last_failure_code" class="cell-note failure-text">{{failureLabel(row.last_failure_code,row.last_failure_message)}}</small></template>
    </ReadonlyTable>
  </QueryState>
  <CursorPager v-if="data" :page="data" :loading="loading" allow-jump @page="cursor=>update({cursor,page:''},false)" @jump="page=>update({page:String(page),cursor:''},false)" />
  <AddMonitorDialog v-if="adding" @close="adding=false" />
  <ElDialog :model-value="!!preview" title="商品主图" width="600px" append-to-body @close="preview=null"><img v-if="preview?.cover_url" class="cover-preview" :src="preview.cover_url" :alt="preview.name||'商品主图'" /></ElDialog>
  <TrendHoverCard v-if="hovered" :row="hovered" :left="position.left" :top="position.top" @enter="holdHover()" @leave="leaveHover()" @preview="hovered && zoom(hovered)" />
  <MonitorDetailDrawer v-if="state.detail" :key="kind+state.detail" :kind="kind" :id="state.detail" :range="state.range as TrendRange|undefined" @close="update({detail:''},false)" @range="range=>update({range},false)" />
</template>
