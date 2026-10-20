<script setup lang="ts">
import {onBeforeUnmount,onMounted,ref,watch} from 'vue'
import {get,ApiError} from '../api/request'
import {friendlyError} from '../api/ux'
type Row={platform_id:string;name:string|null;current_sales:string|null;monitor_status:string|null}
type Page={items:Row[];total:number;offset:number;has_more:boolean}
type Result={ignored_columns:string[];batch_id:string;inserted:number;existing:number;duplicate:number;invalid:number;errors:Array<{row:number;message:string}>}
const kind=ref<'goods'|'shop'>('goods'),sheet=ref(''),file=ref<File|null>(null),busy=ref(false),error=ref(''),result=ref<Result|null>(null)
type History={batch_id:string;source_name?:string;complete:boolean;conflicts:number;files?:{available:number;missing:number;mismatch:number}|null;tables:Record<string,Record<string,number>>}
const histories=ref<History[]>([])
let disposed=false
onBeforeUnmount(()=>{disposed=true})
async function listHistory(){histories.value=(await get<{items:History[]}>('/api/v1/workbench/manage/imports/history')).items}
async function resumeHistory(id:string){busy.value=true;error.value='';try{let state:History;do{state=await write('imports/history/'+id+':apply',{});await listHistory()}while(!state.complete&&!disposed);batch.value=id;offset.value=0;await listBatches();await load()}catch(e){error.value=friendlyError(e,'历史导入尚未完成，可继续原批次')}finally{busy.value=false}}
const historyValue=(h:History,table:string,key:string)=>h.tables[table]?.[key]||0
const view=ref<'uploaded'|'monitored'>('uploaded')
const batches=ref<Array<{batch_id:string;filename:string;count:number}>>([]),batch=ref(''),search=ref(''),offset=ref(0),page=ref<Page|null>(null)
type Runtime={catalog:'primary'|'ready'|'unavailable';schedule_hour:number;targets:Record<'goods'|'shop',{active:number;covered_this_slot:number}>;access:{status:string;error_code?:string};runtime:Record<'worker'|'scheduler',{status:string;at:string|null}>}
const runtime=ref<Runtime|null>(null)
async function refreshStatus(){runtime.value=await get<Runtime>('/api/v1/workbench/manage/status')}
const selected=ref<string[]>([]),receipt=ref('')
const stateLabel=(s:string|null)=>({active:'监控中',paused:'已暂停',removed:'已移除',unavailable:'暂不可用'}[s||'']||'未加入')
async function write(path:string,body:unknown){const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),120000);try{const response=await fetch('/api/v1/workbench/manage/'+path,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:controller.signal});const data=await response.json();if(!response.ok)throw new ApiError(data.error?.code||'MANAGE_FAILED',data.error?.message||data.detail||'操作失败',response.status);return data}finally{clearTimeout(timer)}}
async function enroll(all=false){if(busy.value)return;busy.value=true;error.value='';try{const r=await write('enroll',{kind:kind.value,...(all?{batch_id:batch.value}:{ids:selected.value}),request_id:crypto.randomUUID()});receipt.value=`已加入 ${r.added}，已在监控 ${r.already_active}，关联店铺新增 ${r.shops_added}，跳过暂停/移除 ${r.skipped.length}。`;await load();await refreshStatus();receipt.value+=runtime.value?.access.status==='ready'?'资料将自动补全。':'补全当前暂停或冷却，恢复后继续处理。'}catch(e){error.value=friendlyError(e,'加入失败')}finally{busy.value=false}}
async function control(row:Row,action:'pause'|'resume'|'remove'|'skip-next'){busy.value=true;error.value='';try{await write('control',{kind:kind.value,platform_id:row.platform_id,action});receipt.value=action==='skip-next'?'已跳过下一轮（明日0点）采集，之后恢复正常监控。':'监控状态已更新';await load();await refreshStatus()}catch(e){error.value=friendlyError(e,'操作失败')}finally{busy.value=false}}
let generation=0
async function load(){const current=++generation;error.value='';try{const data=await get<Page>('/api/v1/workbench/manage/catalog',{kind:kind.value,view:view.value,batch_id:batch.value,search:search.value,offset:offset.value});if(current===generation){page.value=data;selected.value=[]}}catch(e){if(current===generation)error.value=friendlyError(e,'目录读取失败')}}
async function listBatches(){const data=await get<{items:typeof batches.value}>('/api/v1/workbench/manage/imports',{kind:kind.value});batches.value=data.items}
async function upload(){if(!file.value||busy.value)return;if(file.value.size>20*1024*1024){error.value='文件超过20MiB，请由管理员按大包导入说明通过SSH传入后导入。';return}busy.value=true;error.value='';result.value=null;try{
 const url=new URL('/api/v1/workbench/manage/imports',location.origin);url.searchParams.set('kind',kind.value);url.searchParams.set('filename',file.value.name);if(sheet.value.trim())url.searchParams.set('sheet',sheet.value.trim())
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),120000)
 try{const response=await fetch(url,{method:'POST',body:file.value,credentials:'same-origin',headers:{'Content-Type':'application/octet-stream'},signal:controller.signal});const data=await response.json();if(!response.ok)throw new ApiError(data.error?.code||'IMPORT_FAILED',data.error?.message||data.detail||'上传失败',response.status);if(data.format==='xhs-history-v1'){await resumeHistory(data.batch_id)}else{result.value=data;batch.value=data.batch_id;offset.value=0;await listBatches();await load()}}finally{clearTimeout(timer)}
 }catch(e){error.value=friendlyError(e,'上传失败，可重新上传同一文件，已入库数据不会重复')}finally{busy.value=false}}
function template(){const header=kind.value==='goods'?'goods_id,title,seller_id,current_price,current_sales,sales_text,sales_precision,sales_observed_at':'seller_id,name,current_sales,sales_text,sales_precision,sales_observed_at,current_fans,fans_precision,fans_observed_at';const url=URL.createObjectURL(new Blob(['\uFEFF'+header+'\n'],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=kind.value+'-template.csv';a.click();URL.revokeObjectURL(url)}
watch(kind,async()=>{batch.value='';offset.value=0;result.value=null;selected.value=[];await Promise.all([load(),listBatches()]).catch(e=>{error.value=friendlyError(e,'读取失败')})})
onMounted(async()=>{await Promise.all([load(),listBatches(),refreshStatus(),listHistory()]).catch(e=>{error.value=friendlyError(e,'读取失败')})})
</script>
<template>
 <section v-if="runtime" class="data-section manage-panel"><div class="section-heading"><h2>运行状态</h2><button class="text-button" @click="refreshStatus">刷新</button></div><p>每日北京时间 {{String(runtime.schedule_hour).padStart(2,'0')}}:00 更新</p><p>监控商品 {{runtime.targets.goods.active}} · 本轮成功 {{runtime.targets.goods.covered_this_slot}}；店铺 {{runtime.targets.shop.active}} · 本轮成功 {{runtime.targets.shop.covered_this_slot}}</p><p>目录读取：{{runtime.catalog==='unavailable'?'连接异常':'正常'}}；补全进程：{{runtime.runtime.worker.status==='running'?'在线':'未检测到近期状态'}}；定时进程：{{runtime.runtime.scheduler.status==='running'?'在线':'未检测到近期状态'}}</p><p v-if="runtime.access.status!=='ready'" class="failure-text">监控访问已暂停 / 冷却：{{runtime.access.error_code}}</p></section>
 <section class="data-section manage-panel">
  <div class="section-heading"><h1>数据管理</h1><span class="muted">上传只入库，选择后加入监控</span></div>
  <div class="manage-controls"><label>数据类型<select v-model="kind" :disabled="busy"><option value="goods">商品</option><option value="shop">店铺</option></select></label><button class="text-button" @click="template">下载CSV模板</button></div>
  <form class="manage-controls" @submit.prevent="upload"><label>CSV / XLSX / 历史数据包<input type="file" accept=".csv,.xlsx,.xhshistory" :disabled="busy" @change="file=($event.target as HTMLInputElement).files?.[0]||null" /></label><label>工作表名称（可选）<input v-model="sheet" maxlength="31" placeholder="有多个数据表时填写" :disabled="busy" /></label><button class="plain-button primary-button" :disabled="busy||!file">{{busy?'正在上传…':'上传入库'}}</button></form>
  <p class="muted">普通表格最多20MiB、50000行；历史包保留全部所选采样，关闭页面后可在原批次继续。ID列使用文本；已存在的数据只补空，不覆盖。未加入监控的上传数据仅运营可见。</p>
  <p v-if="result?.ignored_columns.length" class="muted">已忽略未支持列：{{result.ignored_columns.join('、')}}</p>
  <p v-if="result" role="status">新增 {{result.inserted}}，已有 {{result.existing}}，批内重复 {{result.duplicate}}，无效 {{result.invalid}}。</p>
  <details v-if="result?.errors.length"><summary>查看无效行</summary><p v-for="(item,i) in result.errors.slice(0,50)" :key="i">第{{item.row}}行：{{item.message}}</p><p v-if="result.errors.length>50">仅展示前50条错误，请修正文件后重传。</p></details>
  <p v-if="error" role="alert" class="failure-text">{{error}}</p>
 </section>
 <section v-if="histories.length" class="data-section manage-panel" aria-label="历史数据导入进度">
  <h2>历史数据导入</h2>
  <div v-for="h in histories" :key="h.batch_id">
   <p>{{h.source_name||'历史数据包'}} · {{h.batch_id.slice(0,8)}} · {{h.complete?(h.conflicts?'已导入，存在待核验冲突':h.files?.missing||h.files?.mismatch?'数据已导入，附件待补齐':'导入完成'):'尚未完成'}} <button v-if="!h.complete" class="text-button" :disabled="busy" @click="resumeHistory(h.batch_id)">继续导入</button></p>
   <p class="muted">商品新增 {{historyValue(h,'goods','inserted')}} / 已有 {{historyValue(h,'goods','existing')}}；店铺新增 {{historyValue(h,'shops','inserted')}} / 已有 {{historyValue(h,'shops','existing')}}；原始历史新增 {{historyValue(h,'collection_observations','inserted')}} / 重复 {{historyValue(h,'collection_observations','existing')}}；有效销量历史新增 {{historyValue(h,'collection_observations','normalized_inserted')}} / 已有 {{historyValue(h,'collection_observations','normalized_existing')}}；待核验 {{historyValue(h,'collection_observations','raw_only')}}；冲突 {{h.conflicts}}。</p>
   <p v-if="h.files" class="muted">附件可用 {{h.files.available}}；缺失 {{h.files.missing}}；校验不符 {{h.files.mismatch}}。</p>
   <p class="muted">仅导入资料与历史，不自动加入监控。</p>
  </div>
 </section>
 <section class="data-section manage-panel">
  <form class="manage-controls" @submit.prevent="offset=0;load()"><label>目录范围<select v-model="view" @change="batch='';offset=0;load()"><option value="uploaded">上传目录</option><option value="monitored">监控列表</option></select></label><label v-if="view==='uploaded'">上传批次<select v-model="batch" @change="offset=0;load()"><option value="">全部上传数据</option><option v-for="item in batches" :key="item.batch_id" :value="item.batch_id">{{item.filename}} · {{item.count}}条 · {{item.batch_id.slice(0,6)}}</option></select></label><label>名称 / ID<input v-model="search" placeholder="搜索目录" /></label><button class="plain-button" :disabled="busy">查询</button></form>
  <p class="muted">目录共 {{page?.total||0}} 条；仅监控中的对象每日更新。</p>
  <div v-if="view==='uploaded'" class="manage-controls"><button class="plain-button primary-button" :disabled="busy||!selected.length" @click="enroll()">选中 {{selected.length}} 项加入监控</button><button class="plain-button" :disabled="busy||!batch||!page?.total" @click="enroll(true)">本批全部加入监控</button></div><p v-if="receipt" role="status">{{receipt}}</p>
  <div class="manage-table"><table><thead><tr><th>选择</th><th>名称 / ID</th><th>目录销量</th><th>监控状态</th><th>管理</th></tr></thead><tbody><tr v-for="row in page?.items" :key="row.platform_id"><td><input v-model="selected" type="checkbox" :value="row.platform_id" :disabled="busy||view!=='uploaded'" :aria-label="'选择'+(row.name||row.platform_id)" /></td><td>{{row.name||'未提供名称'}}<small>{{row.platform_id}}</small></td><td>{{row.current_sales??'—'}}</td><td>{{stateLabel(row.monitor_status)}}</td><td><button v-if="row.monitor_status==='active'" class="text-button" :disabled="busy" @click="control(row,'pause')">暂停</button><button v-else-if="row.monitor_status" class="text-button" :disabled="busy" @click="control(row,'resume')">恢复监控</button><button v-if="row.monitor_status==='active'" class="text-button" :disabled="busy" @click="control(row,'skip-next')">跳过明日采集</button><button v-if="row.monitor_status&&row.monitor_status!=='removed'" class="text-button" :disabled="busy" @click="control(row,'remove')">移出监控</button></td></tr></tbody></table><p v-if="page&&!page.items.length" class="section-empty">暂无上传数据</p></div>
  <div class="manage-controls"><button class="plain-button" :disabled="offset===0||busy" @click="offset=Math.max(0,offset-50);load()">上一页</button><button class="plain-button" :disabled="!page?.has_more||busy" @click="offset+=50;load()">下一页</button></div>
 </section>
</template>
<style scoped>
.manage-panel{padding:20px;margin-bottom:20px}.manage-controls{display:flex;gap:16px;align-items:end;flex-wrap:wrap;margin:16px 0}.manage-controls label{display:grid;gap:6px;font-size:13px}.manage-controls input,.manage-controls select{max-width:100%;min-height:36px;padding:6px;border:1px solid #dbe1e8;border-radius:6px}.manage-table{overflow:auto}.manage-table table{width:100%;border-collapse:collapse;text-align:left}.manage-table td,.manage-table th{padding:12px;border-bottom:1px solid #edf0f4}.manage-table td:last-child .text-button+.text-button{margin-left:12px}.manage-table small{display:block;color:#687686;overflow-wrap:anywhere}.manage-table td:nth-child(2){min-width:200px}.section-heading{flex-wrap:wrap}.section-heading h1{font-size:20px}@media(max-width:600px){.manage-panel{padding:12px}.manage-controls{gap:12px}.manage-controls label{width:100%}}
</style>
