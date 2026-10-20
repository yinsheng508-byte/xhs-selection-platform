import {ref} from 'vue'
import {get,ApiError} from './request'
import type {MonitorItem} from './types'
export interface Quota {day:string;limit:number;used:number;reserved:number;remaining:number;resets_at:string}
export interface Session {account:{username:string;role:'student'|'operator';needs_name?:boolean};quota:Quota;preview_label?:string|null;data_mode?:'monitor'|'collected';schedule_hour?:number}
export interface ObjectState {status:'ready'|'pending'|'failed';observed_at:string|null;error_code:string|null}
export interface Receipt {id:string;target_type:'goods'|'shop';platform_id:string;name?:string|null;seller_id:string|null;canonical_url:string;status:string;quota_state:string;goods:ObjectState|null;shop:ObjectState;error_code:string|null;created_at:string|null}
export interface GoodsDistribution {fallback_count?:number;fallback_observed_at?:string|null;total:number;approximate_count:number;buckets:Array<{key:string;label:string;count:number}>}
export interface Overview {distributions:Record<'sales'|'revenue'|'price'|'growth',GoodsDistribution>;summary:Record<'goods'|'shop',{active:number;updated_24h:number;comparable:number}>;rankings:Record<string,MonitorItem[]>;series:Record<'goods'|'shop',Array<{day:string;observed:number;comparable:number;growing:number|null}>>;categories:Array<{category:string;comparable:string;growth:string;approximate_count:string}>;personal?:{category_id:string;name:string;goods:number;shops:number;items:MonitorItem[]};queried_at:string}
function savedLearnerName(){try{return localStorage.getItem('workbench-learner-name')||''}catch{return ''}}
export const learnerName=ref(savedLearnerName())
export function setLearnerName(name:string){
 learnerName.value=name.trim().slice(0,64)
 try{localStorage.setItem('workbench-learner-name',learnerName.value)}catch{/* Optional display preference; access does not depend on storage. */}
}
export const session=ref<Session|null>(null)
export async function refreshSession(){session.value=await get<Session>('/api/v1/workbench/me');return session.value}
export async function write<T>(path:string,body?:unknown):Promise<T>{
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000)
  try{const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',signal:controller.signal,...(body===undefined?{}:{body:JSON.stringify(body)})});const value=await response.json();if(!response.ok||value.error)throw new ApiError(value.error?.code||'REQUEST_FAILED',value.error?.message||'操作失败',response.status);return value as T}finally{clearTimeout(timer)}
}
export async function toggleFavorite(kind:'goods'|'shops',row:MonitorItem){return write<{is_favorite:boolean}>('/api/v1/workbench/favorites',{target_type:kind==='shops'?'shop':'goods',platform_id:row.platform_id,enabled:!row.is_favorite})}
export function receiptLabel(status:string){
 const labels:Record<string,string>={pending:'已添加，资料补全中',partial:'商品已就绪，店铺补全中',completed:'已完成，持续跟踪中',failed:'资料暂未补全',duplicate:'已加入我的监控'}
 return Object.hasOwn(labels,status)?labels[status]:'状态确认中'
}
