import {pinnedDataset} from './edition'
import { get } from './request'
import type { TrendPage } from './types'
export type TrendRange='7d'|'30d'
const cache=new Map<string,{data:TrendPage;until:number}>()
const pending=new Map<string,{controller:AbortController;promise:Promise<TrendPage>;users:Set<symbol>}>()
let epoch=0
export function invalidateTrends(){epoch++;cache.clear()}
export function loadTrend(kind:string,id:string,range:TrendRange,signal:AbortSignal,cursor?:string,fresh=false):Promise<TrendPage>{
  if(signal.aborted)return Promise.reject(new DOMException('Cancelled','AbortError'))
  const key=JSON.stringify([epoch,pinnedDataset.value,kind,id,range,cursor||''])
  const saved=cache.get(key)
  if(!fresh&&saved&&saved.until>Date.now())return Promise.resolve(saved.data)
  let item=pending.get(key)
  if(!item){
    const controller=new AbortController(),generation=epoch
    const promise=get<TrendPage>(`/api/v1/monitoring/${kind}/${encodeURIComponent(id)}/trend`,{range,cursor,granularity:'day'},{signal:controller.signal}).then(data=>{
      if(generation===epoch&&!controller.signal.aborted){cache.set(key,{data,until:Date.now()+60000});while(cache.size>60)cache.delete(cache.keys().next().value!)}return data
    }).finally(()=>{if(pending.get(key)?.controller===controller)pending.delete(key)})
    item={controller,promise,users:new Set()};pending.set(key,item)
  }
  const entry=item,token=Symbol();entry.users.add(token)
  return new Promise((resolve,reject)=>{
    const release=()=>{entry.users.delete(token);signal.removeEventListener('abort',abort)}
    const abort=()=>{release();if(!entry.users.size){entry.controller.abort();if(pending.get(key)===entry)pending.delete(key)}reject(new DOMException('Cancelled','AbortError'))}
    signal.addEventListener('abort',abort,{once:true})
    entry.promise.then(data=>{release();if(!signal.aborted)resolve(data)},error=>{release();reject(error)})
  })
}
