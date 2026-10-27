import {ref} from 'vue'
import {get,ApiError} from './request'
import type {MonitorItem} from './types'
export interface Quota {day:string;limit:number;used:number;reserved:number;remaining:number;resets_at:string}
export interface Session {account:{username:string;role:'student'|'operator';needs_name?:boolean};quota:Quota;preview_label?:string|null;data_mode?:'monitor'|'collected';schedule_hour?:number}
export interface ObjectState {status:'ready'|'pending'|'failed'|'paused'|'removed'|'unavailable'|'seller_unknown'|'not_monitored';observed_at:string|null;error_code:string|null}
export interface Receipt {collection?:{status:string};calculation?:{status:string;reason:string|null;policy_version:string}|null;publication?:{status:string;dataset_id:string|null};initial_item?:{sales_value:string|null;sales_precision:string;observed_at:string|null}|null;visibility_state?:string;id:string;target_type:'goods'|'shop';platform_id:string;name?:string|null;seller_id:string|null;canonical_url:string;status:string;quota_state:string;goods:ObjectState|null;shop:ObjectState;error_code:string|null;created_at:string|null}
export function objectStateLabel(state:ObjectState){const labels:Record<string,string>={ready:'有效样本已取得',pending:'排队或采集中',failed:'采集未成功',paused:'运营已暂停',removed:'运营已移除',unavailable:'暂不可用',seller_unknown:'店铺身份待识别',not_monitored:'店铺关联待补'};return labels[state.status]||'状态待确认'}
export interface GoodsDistribution {fallback_count?:number;fallback_observed_at?:string|null;total:number;approximate_count:number;buckets:Array<{key:string;label:string;count:number}>}
export interface Overview {calculation_version?:string|null;partial?:boolean;data_cutoff?:string|null;dataset_id?:string|null;published_at?:string|null;scope_changed?:boolean;distributions:Record<'sales'|'revenue'|'price'|'growth',GoodsDistribution>;summary:Record<'goods'|'shop',{total?:number;active:number;updated_24h:number;comparable:number}>;rankings:Record<string,MonitorItem[]>;series:Record<'goods'|'shop',Array<{day:string;observed:number;comparable:number;growing:number|null}>>;categories:Array<{category:string;comparable:string;growth:string;approximate_count:string}>;personal?:{category_id:string;name:string;goods:number;shops:number;items:MonitorItem[]};queried_at:string}
function savedLearnerName(){try{return localStorage.getItem('workbench-learner-name')||''}catch{return ''}}
export const learnerName=ref(savedLearnerName())
export function setLearnerName(name:string){
 learnerName.value=name.trim().slice(0,64)
 try{localStorage.setItem('workbench-learner-name',learnerName.value)}catch{/* Optional display preference; access does not depend on storage. */}
}
export const session=ref<Session|null>(null)
const browserKeyStorage='workbench-browser-key'
function savedBrowserKey(){try{const value=localStorage.getItem(browserKeyStorage);return value&&/^[A-Za-z0-9_-]{43}$/.test(value)?value:undefined}catch{return undefined}}
function retainBrowserKey(value?:string|null){if(value&&/^[A-Za-z0-9_-]{43}$/.test(value)){try{localStorage.setItem(browserKeyStorage,value)}catch{/* Cookie login still works when persistent storage is unavailable. */}}}
export async function refreshSession(){const {browser_key,...value}=await get<Session&{browser_key?:string|null}>('/api/v1/workbench/me');retainBrowserKey(browser_key);session.value=value;return session.value}
export async function loginStudent(name:string,password:string){
 const browser_key=savedBrowserKey()
 const result=await write<{status:string;browser_key?:string}>('/api/v1/workbench/login',{password,learner_name:name,...(browser_key?{browser_key}:{})})
 retainBrowserKey(result.browser_key)
 return result
}
export async function write<T>(path:string,body?:unknown):Promise<T>{
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000)
  try{const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',signal:controller.signal,...(body===undefined?{}:{body:JSON.stringify(body)})});const value=await response.json();if(!response.ok||value.error)throw new ApiError(value.error?.code||'REQUEST_FAILED',value.error?.message||'操作失败',response.status);return value as T}finally{clearTimeout(timer)}
}
export async function toggleFavorite(kind:'goods'|'shops',row:MonitorItem){return write<{is_favorite:boolean}>('/api/v1/workbench/favorites',{target_type:kind==='shops'?'shop':'goods',platform_id:row.platform_id,enabled:!row.is_favorite})}
export function receiptLabel(status:string){
 const labels:Record<string,string>={pending:'已添加，资料补全中',partial:'商品已就绪，店铺补全中',completed:'已完成，持续跟踪中',failed:'资料暂未补全',duplicate:'已加入我的监控'}
 return Object.hasOwn(labels,status)?labels[status]:'状态确认中'
}

export function collectionLabel(status:string){const labels:Record<string,string>={pending:"排队中",leased:"采集中",running:"采集中",paused:"已暂停",retry_wait:"等待重试",completed:"本次采集结束",partial_completed:"本次采集部分完成",failed:"本次采集失败",cancelled:"已取消",reused:"复用已有样本"};return labels[status]||"状态待确认"}
