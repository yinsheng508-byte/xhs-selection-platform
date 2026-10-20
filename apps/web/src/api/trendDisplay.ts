import type {TrendPoint} from './types'
import type {TrendRange} from './trend'
const DAY=86400000,SHANGHAI=8*3600000
export function chartNumber(value?:string|null):number|null {
 if(typeof value!=='string'||!/^\-?\d+(\.\d+)?$/.test(value))return null
 const number=Number(value)
 return Number.isFinite(number)&&Math.abs(number)<=Number.MAX_SAFE_INTEGER?number:null
}
function dayIndex(time:number){return Math.floor((time+SHANGHAI)/DAY)}
/** Keep actual daily closing observations; missing dates remain null, never forward-filled. */
export function dailyTrend(points:TrendPoint[],range:TrendRange,end?:string){
 const times=points.map(p=>Date.parse(p.observed_at)).filter(Number.isFinite)
 const anchor=end?Date.parse(end):times.length?Math.max(...times):Date.now()
 const last=dayIndex(Number.isFinite(anchor)?anchor:Date.now()),length=range==='30d'?30:7
 const days=Array.from({length},(_,i)=>({day:new Date((last-length+1+i)*DAY).toISOString().slice(0,10),point:null as TrendPoint|null,growthPoint:null as TrendPoint|null,successful:0,failed:0}))
 for(const point of points){
  const time=Date.parse(point.observed_at),index=dayIndex(time)-(last-length+1),day=days[index]
  if(!day||!Number.isFinite(time)||time>(Number.isFinite(anchor)?anchor:Date.now()))continue
  if(!['success','partial_success'].includes(point.fetch_status)||chartNumber(point.sales_value)===null){day.failed++;continue}
  day.successful++
  const later=(previous:TrendPoint|null)=>!previous||time>Date.parse(previous.observed_at)||(time===Date.parse(previous.observed_at)&&BigInt(point.id)>BigInt(previous.id))
  if(later(day.point))day.point=point
  if(chartNumber(point.estimated_24h_growth)!==null&&later(day.growthPoint))day.growthPoint=point
 }
 return days
}
/** Enough precision to keep neighbouring axis ticks distinct at 37,000–38,000. */
export function trendAxisLabel(value:number){
 return new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2}).format(value)
}
