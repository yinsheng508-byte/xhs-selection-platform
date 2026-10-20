import {ApiError} from './request'

// Writes are deliberately limited to this explicitly requested feature.
export async function categoryWrite<T>(method:'POST'|'PATCH'|'DELETE',path:string,body:unknown={}):Promise<T> {
  if (!/^\/api\/v1\/product-categories(?:\/(?:assign|[a-f0-9-]{36}(?:\/monitor)?))?$/.test(path)) throw new ApiError('INVALID_ENDPOINT','分类操作地址无效')
  const controller=new AbortController()
  const timer=setTimeout(()=>controller.abort(),10000)
  try {
    const response=await fetch(path,{method,signal:controller.signal,credentials:'same-origin',headers:{Accept:'application/json','Content-Type':'application/json'},body:JSON.stringify(body)})
    let value:unknown
    try {value=await response.json()} catch {throw new ApiError('INVALID_RESPONSE','分类操作响应无法读取，请刷新确认结果',response.status,true)}
    const error=value&&typeof value==='object'&&'error' in value?(value as {error:{code?:string;message?:string}}).error:null
    if(!response.ok||error)throw new ApiError(error?.code||'CATEGORY_WRITE_FAILED',error?.message||'分类操作失败',response.status)
    return value as T
  } catch(error) {
    if(error instanceof ApiError)throw error
    throw new ApiError('CATEGORY_CONNECTION_FAILED','操作结果暂未确认，请刷新后核对',0,true)
  } finally {clearTimeout(timer)}
}
