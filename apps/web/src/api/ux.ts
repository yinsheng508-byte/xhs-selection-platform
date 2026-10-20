import {ApiError} from './request'

/** Translate known outcomes without exposing internal codes or response bodies. */
export function friendlyError(error:unknown,fallback:string):string {
  if(error instanceof ApiError){
    const labels:Record<string,string>={
      NETWORK_ERROR:'网络连接暂时不可用，请检查网络后重试。',
      TIMEOUT:'响应较慢，请稍后重试。你的输入已保留。',
      DAILY_QUOTA_EXCEEDED:'今天的10个添加名额已用完，明天00:00后可继续添加。',
      MONITOR_MANAGED_BY_OPERATOR:'这个商品或店铺已暂停跟踪，请联系课程运营。',
      IDEMPOTENCY_CONFLICT:'链接已经改变，请重新编辑后再添加。',
      INVALID_MONITOR_LINK:'请粘贴一个小红书商品或店铺的分享文案、短链或完整链接。',
      SHORT_LINK_UNAVAILABLE:'短链暂时无法解析，请稍后重试，或从小红书重新复制分享链接。',
      INVALID_PAYLOAD:'请检查输入，粘贴一个小红书商品或店铺的分享链接。',
      LOGIN_REQUIRED:'登录已过期，请重新登录后继续。',
      LOGIN_FAILED:'密码不正确，请检查后重试。',
    }
    if(Object.hasOwn(labels,error.code))return labels[error.code]
    if(error.status===401)return '登录已过期，请重新输入密码。'
    if(error.status===403)return '当前操作未能完成，请重新登录；仍有问题时联系课程运营。'
    if(error.status>=500)return '服务暂时没有响应，请稍后再试。你的输入已保留。'
  }
  if(error instanceof TypeError)return '网络连接暂时不可用，请检查网络后重试。'
  if(error instanceof DOMException&&error.name==='AbortError')return '响应较慢，请重试。你的输入已保留。'
  return fallback
}
