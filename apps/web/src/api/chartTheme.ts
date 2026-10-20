/** Local chart palette, aligned with the workbench's text and surface tokens. */
export const chartColors={goods:'#a43d53',shop:'#438777',bar:'#ba8b98',interval:'#c3cddc',text:'#657184',grid:'#edf0f5'}
export const chartText={fontFamily:'-apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif',fontSize:11,color:chartColors.text}
export const chartSplit={lineStyle:{color:chartColors.grid,type:'dashed' as const}}
export const chartTooltip={trigger:'axis' as const,renderMode:'richText' as const,confine:true,backgroundColor:'#fff',borderColor:'#e2e7ef',borderWidth:1,padding:12,textStyle:{...chartText,fontSize:12,color:'#354158'},extraCssText:'box-shadow:0 8px 28px rgba(35,48,73,.08);border-radius:7px;'}
