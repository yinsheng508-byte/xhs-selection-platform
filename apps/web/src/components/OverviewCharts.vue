<script setup lang="ts">
import {computed,onMounted,onBeforeUnmount,watch,nextTick} from 'vue'
import {init,use,type ECharts} from 'echarts/core'
import {PieChart} from 'echarts/charts'
import {TooltipComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
import WorkbenchIcon from './WorkbenchIcon.vue'
import {formatDecimal,growthDateLabel} from '../api/format'
import type {Overview} from '../api/workbench'
import {chartText,chartTooltip} from '../api/chartTheme'
use([PieChart,TooltipComponent,CanvasRenderer])
const props=defineProps<{data:Overview}>()
const palette=['#a43d53','#cb8497','#6c87b9','#4e9688','#d3a064','#9989b5','#7d9cba','#bc927d']
const cards=computed(()=>[
 {key:'sales' as const,title:'商品销量分布图',unit:'累计销量',caption:'按商品最新累计销量分组，包含平台显示的概数。'},
 {key:'price' as const,title:'商品价格分布图',unit:'当前价格 · 元',caption:'按商品当前展示价格分组，0元商品归入1元以下。'},
 {key:'growth' as const,title:'商品日增分布图',unit:'预估日增 · 件/天',caption:'0件单独统计，其他按预估日增分组；概数未变化时归入暂无数据。暂无数据不计作0。'},
].map(card=>({...card,distribution:props.data.distributions?.[card.key]})))
const nodes:Array<HTMLDivElement|undefined>=[],charts:Array<ECharts|undefined>=[]
let resize:ResizeObserver|undefined,disposed=false
function setNode(node:unknown,index:number){nodes[index]=node instanceof HTMLDivElement?node:undefined}
function bucketColor(index:number,last:number){return index===last?'#dce2eb':palette[index%palette.length]}
function percentage(count:number,total:number){return total?new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1}).format(count/total*100)+'%':'0%'}
async function syncCharts(){
 await nextTick();if(disposed)return
 resize?.disconnect()
 cards.value.forEach((card,i)=>{
  const node=nodes[i],distribution=card.distribution
  if(!node||!distribution){charts[i]?.dispose();charts[i]=undefined;return}
  const chart=charts[i]||(charts[i]=init(node));resize?.observe(node)
  chart.setOption({animation:false,textStyle:chartText,color:palette,
   tooltip:{...chartTooltip,trigger:'item',formatter:(p:{dataIndex:number})=>{const bucket=distribution.buckets[p.dataIndex];return bucket?`${bucket.label}\n${formatDecimal(String(bucket.count))} 件商品 · ${percentage(bucket.count,distribution.total)}`:''}},
   series:[{type:'pie',radius:['48%','74%'],center:['50%','50%'],avoidLabelOverlap:true,
    label:{show:false},labelLine:{show:false},minAngle:0,itemStyle:{borderColor:'#fff',borderWidth:2,borderRadius:3},
    emphasis:{scaleSize:5},data:distribution.buckets.map((bucket,index)=>({name:bucket.label,value:bucket.count,itemStyle:{color:bucketColor(index,distribution.buckets.length-1)}}))}],
  },true)
 })
}
onMounted(()=>{resize=new ResizeObserver(()=>charts.forEach(chart=>chart?.resize()));void syncCharts()})
watch(()=>props.data.distributions,syncCharts)
onBeforeUnmount(()=>{disposed=true;resize?.disconnect();charts.forEach(chart=>chart?.dispose())})
</script>
<template><div class="overview-charts goods-distributions" aria-label="商品数据分布">
 <section v-for="(card,index) in cards" :key="card.key" class="data-section distribution-card">
  <div class="section-heading"><h2>{{card.title}}</h2><small class="muted">{{card.unit}}</small></div>
  <div class="chart-body">
   <div v-if="card.distribution?.total" class="distribution-plot">
    <div :ref="node=>setNode(node,index)" class="distribution-chart" role="img" :aria-label="card.title+'，各区间数量与占比见下方'" />
    <div class="distribution-center" aria-hidden="true"><strong>{{formatDecimal(String(card.distribution.total))}}</strong><span>件商品</span></div>
   </div>
   <div v-else class="chart-empty"><WorkbenchIcon name="goods" /><strong>暂无可统计的商品</strong></div>
   <ul v-if="card.distribution" class="distribution-legend" :aria-label="card.title+'明细'">
    <li v-for="(bucket,i) in card.distribution.buckets" :key="bucket.key"><span class="distribution-swatch" :style="{background:bucketColor(i,card.distribution.buckets.length-1)}" aria-hidden="true" /><span class="distribution-label">{{bucket.label}}</span><strong>{{formatDecimal(String(bucket.count))}}<small>件</small></strong><span class="distribution-percent">{{percentage(bucket.count,card.distribution.total)}}</span></li>
   </ul>
   <p class="chart-caption">{{card.caption}}<template v-if="card.key==='growth'&&card.distribution?.fallback_count">其中 {{formatDecimal(String(card.distribution.fallback_count))}} 件沿用 {{growthDateLabel({growth_is_fallback:true,growth_observed_at:card.distribution.fallback_observed_at})}}（今天间隔不足6小时）。</template></p>
  </div>
 </section>
 <p class="distribution-scope">统计可见且未移除的商品，暂无数据单独展示。销量和日增的0单列；其余区间含下限、不含上限，最高档含下限。日增大于0且小于10件归入1–10件档；占比按各图参与商品数计算。</p>
</div></template>
