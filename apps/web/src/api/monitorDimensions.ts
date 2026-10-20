import type {MonitorItem} from './types'
export type Dimension={key:keyof MonitorItem & string;label:string;minWidth:number;align?:'left'|'right';type:'text'|'number'|'category'|'status'|'time';fields:string[];integer?:boolean}
export function monitorDimensions(goods:boolean):Dimension[]{return [
 {key:'name' as const,label:goods?'商品':'店铺',minWidth:350,type:'text',fields:['name_text']},
 ...(goods?[
 {key:'category_name' as const,label:'分类',minWidth:110,type:'category' as const,fields:['category']},
 {key:'shop_name' as const,label:'所属店铺',minWidth:130,type:'text' as const,fields:['shop_text']},
 {key:'current_price' as const,label:'价格',minWidth:110,align:'right' as const,type:'number' as const,fields:['price_min','price_max']},
 ]:[]),
 {key:'current_sales' as const,label:goods?'商品销量':'店铺总销量',minWidth:110,align:'right',type:'number',fields:['sales_min','sales_max'],integer:true},
 ...(goods?[{key:'estimated_24h_growth' as const,label:'商品日增',minWidth:110,align:'right' as const,type:'number' as const,fields:['growth_min','growth_max']}]:[]),
 {key:'current_fans' as const,label:'店铺粉丝',minWidth:105,align:'right',type:'number',fields:['fans_min','fans_max'],integer:true},
 ...(goods?[
 {key:'shop_sales' as const,label:'店铺总销量',minWidth:115,align:'right' as const,type:'number' as const,fields:['shop_sales_min','shop_sales_max'],integer:true},
 {key:'shop_growth' as const,label:'店铺日增',minWidth:110,align:'right' as const,type:'number' as const,fields:['shop_growth_min','shop_growth_max']},
 ]:[{key:'estimated_24h_growth' as const,label:'店铺日增',minWidth:110,align:'right' as const,type:'number' as const,fields:['growth_min','growth_max']}]),
 {key:'sales_fans_ratio' as const,label:goods?'商品粉销比':'店铺粉销比',minWidth:100,align:'right',type:'number',fields:['ratio_min','ratio_max']},
 {key:'monitor_status' as const,label:'状态',minWidth:95,type:'status',fields:['monitor_status']},
 {key:'last_success_at' as const,label:'最近更新',minWidth:115,type:'time',fields:['success_from','success_to']},
]}
export function dimensionActive(d:Dimension,state:Record<string,string>){return d.fields.some(key=>!!state[key])}
