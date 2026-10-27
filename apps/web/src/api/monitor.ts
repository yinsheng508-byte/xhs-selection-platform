import type { MonitorItem } from './types'
export function safeLink(value?: string|null): string|undefined {
  if (!value) return undefined
  try { const u=new URL(value); return ['https:','http:'].includes(u.protocol) ? u.href : undefined } catch { return undefined }
}
export function reasonLabel(code?:string|null) {
  const labels:Record<string,string>={SOURCE_UNCALIBRATED:'此来源尚未校准，暂不比较',SOURCE_CHANGED:'来源变化，本次建立新基线',POST_ANOMALY_BASELINE:'异常后重新建立基线，等待后续记录',APPROXIMATE_COUNTER:'页面为概数，只能确认档位，不能估算精确日增',INTERVAL_TOO_LONG:'没有36小时内可比较的前值',ONLY_ONE_OBSERVATION:'只有一次有效销量记录',INTERVAL_TOO_SHORT:'相邻记录间隔未超过6小时',CALCULATION_PENDING:'销量已保存，日增正在计算',HISTORY_INPUT_ONLY:'手机历史销量，仅用于衔接基线',NO_VALID_SALES:'本次没有取得有效销量',SAMPLING_TIME_CONFLICT:'同一采样时间的销量有冲突，待核对',NOT_MONITORED:'尚未开始连续监控',BASELINE_ONLY:'等待下一次销量记录',MIXED_PRECISION:'两次销量的统计方式不同',APPROXIMATE_VERSION_MISMATCH:'页面概数的显示方式变化',APPROXIMATE_UNCHANGED:'平台销量概数未变化，无法判断真实日增',SALES_DECREASE:'销量减少，暂不估算日增'}
  return code && Object.hasOwn(labels,code) ? labels[code] : '正在积累日增数据'
}
export function sourceLabel(code:string) { const labels:Record<string,string>={collected_catalog:'已采集数据',user_specified:'手动添加',goods_detail:'商品网页',manual_link:'手工链接',collection:'采集结果',goods_shop:'商品关联',user:'用户指定',condition:'条件筛选',condition_filter:'条件筛选',category:'自定义分类',recommendation:'推荐确认',shop_ssr:'店铺网页',http_structured:'商品网页',browser_dom:'浏览器页面',app_capture:'App采集',app_detail:'App详情'}; return Object.hasOwn(labels,code)?labels[code]:code }
export function observationKey(row:Pick<MonitorItem,'current_observation_id'|'latest_observed_at'|'latest_fetch_status'>) { return JSON.stringify([row.current_observation_id,row.latest_observed_at,row.latest_fetch_status]) }
export function detailParams(row:MonitorItem) { return {detail:row.platform_id} }

export function fetchStatusLabel(code?:string|null){const labels:Record<string,string>={success:'更新成功',partial_success:'已更新，部分资料待补全',failed:'更新未成功',risk:'需要人工处理',unavailable:'暂不可用'};return code&&Object.hasOwn(labels,code)?labels[code]:code?'更新状态待确认':'—'}
export function failureLabel(code?:string|null,_message?:string|null){
 const labels:Record<string,string>={
  MONITOR_ITEM_FROZEN:'商品被平台冻结，已停止该商品的自动更新；恢复后需运营重新启用',
  MONITOR_SESSION_REFRESH_FAILED:'采集会话刷新失败，当次未读取到平台数据',
  MONITOR_SESSION_EMPTY:'采集会话尚未就绪，当次未读取到平台数据',
  MONITOR_IDENTITY_UNAVAILABLE:'暂无可用采集连接，本次未读取数据',
  MONITOR_SESSION_RESTRICTED:'采集会话受到平台限制，需运营完成验证',
  MONITOR_ACCESS_BLOCKED:'平台拒绝访问（HTTP 461），需运营处理访问限制',
  AUTH_REQUIRED:'平台要求重新登录，需运营恢复登录状态',
  SECURITY_CHALLENGE:'平台要求安全验证，需运营人工处理',
  RATE_LIMITED:'平台限制访问频率，本次读取已停止',
  MONITOR_RATE_LIMITED:'平台限制访问频率，本次读取已停止',
  MONITOR_FETCH_TIMEOUT:'读取平台数据超时，本次更新未完成',
  MONITOR_FETCH_FAILED:'连接平台失败，本次未取得数据',
  MONITOR_HTTP_STATUS:'平台返回异常响应，本次未取得数据',
  MONITOR_UNKNOWN_BUSINESS_ERROR:'平台返回业务错误，需运营核查返回原因',
  MONITOR_BASELINE_MISSING:'页面未提供可用销量，本次未建立销量记录',
  MONITOR_SHOP_FIELDS_INCOMPLETE:'店铺销量或粉丝信息不完整，本次未更新',
  MONITOR_PARSE_CHANGED:'平台页面结构变化，需运营检查采集规则',
  MONITOR_SSR_STATE_MISSING:'店铺页面缺少数据，本次未取得店铺信息',
  MONITOR_SSR_JSON_CHANGED:'店铺数据格式变化，需运营检查采集规则',
  MONITOR_IDENTITY_MISMATCH:'平台返回的对象与请求不符，已停止写入',
  MONITOR_COMPONENT_CONFLICT:'平台页面返回的数据冲突，已停止写入',
  MONITOR_EVIDENCE_HASH_MISMATCH:'采集数据校验未通过，已停止写入',
  MONITOR_TARGET_URL_MISMATCH:'平台响应地址与请求不符，已停止写入',
  MONITOR_REDIRECT_BLOCKED:'平台跳转到未核验地址，已停止读取',
  MONITOR_REDIRECT_LIMIT:'平台页面跳转次数过多，本次未取得数据',
  MONITOR_RESPONSE_TOO_LARGE:'平台响应数据过大，本次读取已停止',
  MONITOR_PARSE_BUDGET:'平台数据超出解析范围，需运营检查采集规则',
  MONITOR_INVALID_INPUT:'商品或店铺编号无效，需运营检查链接',
  MONITOR_TARGET_TYPE_MISMATCH:'请求对象类型不符，已停止写入',
  MONITOR_BUDGET_EXHAUSTED:'本轮采集额度已用完，更新等待后续排期',
  MONITOR_WORKER_STOPPED:'采集服务已停止，本次更新未完成',
 }
 if(!code)return '无'
 if(Object.hasOwn(labels,code))return labels[code]
 // Never expose arbitrary response messages, SQL, paths or credentials.
 const safeCode=/^[A-Z][A-Z0-9_]{0,63}$/.test(code)?`（${code}）`:''
 return `更新失败${safeCode}，需运营核查错误记录`
}
