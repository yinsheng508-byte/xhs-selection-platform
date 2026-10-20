<script setup lang="ts">
import {computed,onMounted,onBeforeUnmount,ref,watch,nextTick} from 'vue'
import {init,use,type ECharts,type EChartsCoreOption} from 'echarts/core'
import {LineChart,BarChart} from 'echarts/charts'
import {GridComponent,TooltipComponent,LegendComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
import type {TrendPoint} from '../api/types'
import {formatQuantity,formatGrowth,formatDecimal,formatTime} from '../api/format'
import {dailyTrend,chartNumber,trendAxisLabel} from '../api/trendDisplay'
import type {TrendRange} from '../api/trend'
import {reasonLabel} from '../api/monitor'
import WorkbenchIcon from './WorkbenchIcon.vue'
import {chartColors,chartText,chartSplit,chartTooltip} from '../api/chartTheme'
use([LineChart,BarChart,GridComponent,TooltipComponent,LegendComponent,CanvasRenderer])
const props=withDefaults(defineProps<{points:TrendPoint[];mode?:'sales'|'growth';range?:TrendRange;windowEnd?:string}>(),{mode:'sales',range:'7d'})
const el=ref<HTMLDivElement>()
let chart:ECharts|undefined,resize:ResizeObserver|undefined
const numeric=chartNumber
const days=computed(()=>dailyTrend(props.points,props.range,props.windowEnd))
const validDays=computed(()=>days.value.filter(d=>d.point).length)
const unsafe=computed(()=>props.points.some(p=>[p.sales_value,p.delta_value,p.estimated_24h_growth].some(value=>value!=null&&numeric(value)===null)))
const hasValues=computed(()=>days.value.some(d=>props.mode==='sales'?!!d.point:!!d.growthPoint))
let disposed=false
async function syncChart(){
 await nextTick()
 if(disposed)return
 if(!el.value){resize?.disconnect();chart?.dispose();chart=undefined;return}
 if(!chart){chart=init(el.value);resize=new ResizeObserver(()=>chart?.resize());resize.observe(el.value)}
 draw()
}
function tooltip(raw:unknown){
  const param=(Array.isArray(raw)?raw[0]:raw) as {dataIndex?:number}|undefined
  const day=param?.dataIndex!==undefined?days.value[param.dataIndex]:undefined,p=props.mode==='growth'?day?.growthPoint:day?.point
  if(!day)return ''
  if(!p)return `${day.day}\n暂无有效销量记录`
  return [day.day,`采样时间：${formatTime(p.observed_at)}`,`累计销量：${formatQuantity(p.sales_value,p.sales_precision)}`,
    `期间增长：${formatQuantity(p.delta_value,p.input_precision)}（${formatDecimal(p.interval_hours)} 小时）`,
    `预估日增：${formatGrowth(p.estimated_24h_growth,p.input_precision)}`,
    p.sales_precision==='approximate'?`页面显示概数：${p.sales_text||'—'}`:'',
    p.estimated_24h_growth===null?reasonLabel(p.ineligible_reason):'',
  ].filter(Boolean).join('\n')
}
function draw(){
  if(!chart)return
  const data=days.value.map(d=>({value:d.point?numeric(d.point.sales_value):null,symbol:d.point?.sales_precision==='approximate'?'emptyCircle':'circle',symbolSize:7}))
  const axis={type:'category',boundaryGap:false,data:days.value.map(d=>d.day),axisLabel:{hideOverlap:true,interval:props.range==='30d'?2:0,showMinLabel:true,showMaxLabel:true,formatter:(value:string)=>value.slice(5).replace('-','/'),...chartText},axisTick:{show:false},axisLine:{show:false},splitLine:{show:false}}
  const sales=props.mode==='sales'
  const option:EChartsCoreOption={animation:false,textStyle:chartText,
    tooltip:{...chartTooltip,formatter:tooltip,axisPointer:{type:'line',lineStyle:{color:'#c7ceda',type:'dashed'}}},
    legend:{show:!sales,top:0,right:8,itemWidth:16,itemHeight:7,icon:'roundRect',data:['期间增长','预估日增'],textStyle:chartText},
    grid:{left:12,right:18,top:sales?24:40,bottom:14,containLabel:true},
    xAxis:{...axis,axisLabel:{...axis.axisLabel,margin:14}},
    yAxis:{type:'value',scale:sales,minInterval:sales?1:0.01,splitNumber:4,axisLabel:{...chartText,hideOverlap:true,formatter:trendAxisLabel},splitLine:chartSplit},
    series:sales?[{name:'累计销量',type:'line',smooth:false,connectNulls:true,data,showSymbol:true,
      lineStyle:{width:2.5,color:chartColors.goods},
      areaStyle:{color:{type:'linear',x:0,y:0,x2:0,y2:1,colorStops:[{offset:0,color:'rgba(164,61,83,.14)'},{offset:1,color:'rgba(164,61,83,.01)'}]}},
      itemStyle:{color:chartColors.goods,borderWidth:2,borderColor:'#fff'},emphasis:{scale:1.6}}]:[
      {name:'期间增长',type:'bar',barMaxWidth:28,itemStyle:{color:'#c1cbd9',borderRadius:[4,4,0,0]},data:days.value.map(d=>d.growthPoint?numeric(d.growthPoint.delta_value):null)},
      {name:'预估日增',type:'line',smooth:false,connectNulls:true,symbolSize:7,itemStyle:{color:chartColors.shop,borderWidth:2,borderColor:'#fff'},lineStyle:{width:2.5,color:chartColors.shop},data:days.value.map(d=>d.growthPoint?numeric(d.growthPoint.estimated_24h_growth):null)}],
  }
  chart.setOption(option,true)
}
onMounted(syncChart)
watch(()=>[props.points,props.mode,props.range,props.windowEnd],syncChart)
onBeforeUnmount(()=>{disposed=true;resize?.disconnect();chart?.dispose()})
</script>
<template><div><p v-if="hasValues" class="chart-caption">{{range==='7d'?'按天展示':'每3天标注'}} · {{mode==='sales'?'每日最后有效销量 · ● 精确 / ○ 概数':'当日最后有效日增 · 不累加重叠区间'}}</p><div v-if="hasValues" ref="el" class="trend-chart" role="img" :aria-label="mode==='sales'?'累计销量趋势':'期间增长与预估日增趋势'" /><div v-else class="chart-empty trend-empty"><WorkbenchIcon name="growth" /><strong>{{mode==='growth'?'日增数据积累中':'暂无可绘制的销量'}}</strong><p>{{mode==='growth'?'需要两次间隔超过6小时的有效销量记录；无结果的日期不补0。':'更新记录已保留，取得有效销量后会在这里展示。'}}</p></div><p v-if="hasValues&&mode==='sales'&&validDays===1" class="muted">当前仅1天有有效记录，后续日期更新后连接成趋势。</p><p v-if="unsafe" class="failure-text">部分数值超出图表精确范围，请以更新记录中的数值为准。</p></div></template>
