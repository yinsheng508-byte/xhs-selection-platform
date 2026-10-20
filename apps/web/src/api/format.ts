export function formatDecimal(value: unknown): string {
  if (typeof value !== 'string' || !/^-?\d+(\.\d+)?$/.test(value)) return '—'
  const negative = value.startsWith('-')
  const [whole, fraction] = value.replace(/^-/, '').split('.')
  if (fraction === undefined) return value.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  const scaled = BigInt(whole!) * 100n + BigInt((fraction + '00').slice(0, 2)) + (fraction[2] && fraction[2] >= '5' ? 1n : 0n)
  return (negative && scaled !== 0n ? '-' : '') + (scaled / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',') + '.' + (scaled % 100n).toString().padStart(2, '0')
}
export function formatQuantity(value: unknown, precision?: string | null): string {
  if (precision === 'missing') return '—'
  const text = formatValue(value)
  return text !== '—' && precision === 'approximate' ? `约 ${text}` : text
}
export function formatValue(value: unknown): string {
  return formatDecimal(typeof value==='string' ? value.replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'') : value)
}
export function formatTime(value: unknown): string {
  if (typeof value !== 'string' || !/(Z|[+-]\d{2}:\d{2})$/.test(value) || Number.isNaN(Date.parse(value))) return '—'
  return new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date(value))
}

export function formatRatio(value:unknown,precision?:string|null):string {
 if(typeof value!=='string'||!/^\d+(\.\d+)?$/.test(value)||precision==='missing')return '—'
 const [whole,fraction='']=value.split('.')
 const scaled=BigInt(whole!)*100n+BigInt((fraction+'00').slice(0,2))+(fraction[2]&&fraction[2]>='5'?1n:0n)
 const text=scaled===0n&&/[1-9]/.test(value)?'< 0.01':formatDecimal((scaled/100n).toString())+'.'+(scaled%100n).toString().padStart(2,'0')
 return precision==='approximate'?'约 '+text:text
}

/** Display estimates to two decimals without rounding the source or losing large integers. */
export function formatGrowth(value: unknown, precision?: string | null): string {
  if (precision === 'missing' || typeof value !== 'string' || !/^-?\d+(\.\d+)?$/.test(value)) return '—'
  const text = formatDecimal(value.includes('.') ? value : value + '.00')
  return precision === 'approximate' ? `约 ${text}` : text
}

/** Current price × daily sales estimate, using decimal integers before money rounding. */
export function formatEstimatedRevenue(growth: unknown, price: unknown, precision?: string | null): string {
  if (precision === 'missing' || typeof growth !== 'string' || typeof price !== 'string' ||
      !/^-?\d+(\.\d+)?$/.test(growth) || !/^\d+(\.\d+)?$/.test(price)) return '—'
  const [growthWhole, growthFraction = ''] = growth.replace(/^-/, '').split('.')
  const [priceWhole, priceFraction = ''] = price.split('.')
  const scale = growthFraction.length + priceFraction.length
  const product = BigInt(growthWhole! + growthFraction) * BigInt(priceWhole! + priceFraction)
  const digits = product.toString().padStart(scale + 1, '0')
  const value = (growth.startsWith('-') ? '-' : '') +
    (scale ? digits.slice(0, -scale) + '.' + digits.slice(-scale) : digits)
  return (precision === 'approximate' ? '约 ' : '') + '¥ ' + formatGrowth(value)
}

/** Use the source day in Shanghai; never imply yesterday's estimate was sampled today. */
export function growthDateLabel(item:{growth_is_fallback?:boolean;growth_observed_at?:string|null}):string {
  if(!item.growth_is_fallback||!item.growth_observed_at)return ''
  const day=formatTime(item.growth_observed_at)
  return day==='—'?'':day.slice(0,10).replaceAll('/','-')+' 日增'
}

export function salesPeriodLabel(item:{seven_day_start?:string|null;seven_day_end?:string|null}):string {
  return item.seven_day_start&&item.seven_day_end?item.seven_day_start+' 至 '+item.seven_day_end:''
}
