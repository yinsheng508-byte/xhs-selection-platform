<script setup lang="ts">
import {computed,onBeforeUnmount,ref,nextTick} from 'vue'
import {ElDialog} from 'element-plus'
import 'element-plus/es/components/dialog/style/css'
import {session,write,refreshSession,receiptLabel,collectionLabel,objectStateLabel,type Receipt,type ObjectState} from '../api/workbench'
import {get} from '../api/request'
import {friendlyError} from '../api/ux'
const emit=defineEmits<{close:[];changed:[]}>()
const link=ref(''),busy=ref(false),error=ref(''),input=ref<HTMLTextAreaElement>()
const result=ref<Receipt|null>(null)
let key=crypto.randomUUID(),disposed=false,reading=false
const accepted=computed(()=>!!result.value)
const resultDescription=computed(()=>{
 if(!result.value)return ''
 return {pending:'链接已加入你的监控列表，等待补全资料。可以先关闭窗口，稍后再看。',partial:'商品首采已取得，正式榜单待下次发布；店铺继续补全。关闭后可到“我的监控”查看。',completed:'首采已完成，正式列表待下次发布，可到“我的监控”查看首采结果。',failed:'这次未能完成资料补全，已保留添加记录。可稍后查看，或联系课程运营。',duplicate:'已加入你的监控，同一链接不会重复采集。'}[result.value.status]||'已加入我的监控。'
})
function objectLabel(state:ObjectState){return objectStateLabel(state)}
async function load(){
 if(reading||disposed)return
 reading=true
 try{
  const data=await get<Receipt>('/api/v1/workbench/submissions/'+result.value!.id)
  if(!disposed){
   const updated=data
   if(updated.id===result.value?.id){const progressed=JSON.stringify(result.value)!==JSON.stringify(updated);result.value=updated;if(progressed)emit('changed')}
  }
  if(!(result.value?.goods?.status==='pending'||result.value?.shop?.status==='pending'))await refreshSession()
 }catch{/* Keep the current result if a progress refresh fails. */}
 finally{reading=false}
}
async function submit(){
 if(busy.value||accepted.value||!link.value.trim())return
 busy.value=true;error.value=''
 try{result.value=await write<Receipt>('/api/v1/workbench/submissions',{link:link.value.trim(),idempotency_key:key});void load();emit('changed')}
 catch(e){error.value=friendlyError(e,'添加没有完成，请检查链接后重试。')}
 finally{busy.value=false}
}
async function refreshQuota(){try{await refreshSession()}catch{/* Keep the last known quota on a temporary read failure. */}}
void refreshQuota()
const timer=setInterval(()=>{if(!document.hidden&&['pending','partial'].includes(result.value?.status||''))void load()},3000)
onBeforeUnmount(()=>{disposed=true;clearInterval(timer)})
function changed(){key=crypto.randomUUID();result.value=null;error.value=''}
async function another(){link.value='';changed();await nextTick();input.value?.focus()}
</script>
<template><ElDialog :model-value="true" title="添加商品或店铺" width="min(600px, calc(100vw - 24px))" append-to-body :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" @close="emit('close')">
 <form class="add-form" @submit.prevent="submit">
  <p class="quota-note"><span>今天还可以添加 <strong>{{session?.quota.remaining??'—'}}</strong> 个</span><span>每日合计10个<br />北京时间00:00重置</span></p>
  <label>小红书商品或店铺链接<textarea ref="input" v-model="link" :disabled="busy" placeholder="粘贴小红书分享文案、短链或完整商品 / 店铺链接" maxlength="2048" rows="3" required :aria-invalid="!!error" :aria-describedby="error?'link-error link-help':'link-help'" @input="changed" /></label>
  <p id="link-help" class="add-help">支持直接粘贴分享文案或短链。添加后每天自动更新；商品所属店铺会一起跟踪，不额外占额度。直接添加店铺时，仅跟踪该店铺。</p>
  <p v-if="error" id="link-error" role="alert" class="failure-text">{{error}}</p>
  <div v-if="result" role="status" class="submit-result" :class="'submit-result--'+result.status"><h3>{{receiptLabel(result.status)}}</h3><p>{{result.target_type==='shop'&&result.status==='completed'?'店铺资料已补全，后续销量会持续更新。':resultDescription}}</p><p v-if="result.quota_state==='free'">本次不占用添加额度。</p><p v-else-if="result.quota_state==='released'">本次预占额度已退回提交当天。</p><p v-else-if="result.quota_state==='reserved'">暂占1个额度；首次补全完全失败会退回提交当天。</p>
   <p v-if="result.collection">采集任务：{{collectionLabel(result.collection.status)}}</p><div class="result-objects"><RouterLink v-if="result.goods" :to="{path:'/goods',query:{view:'mine'}}" @click="emit('close')">查看商品 · {{objectLabel(result.goods)}} →</RouterLink><RouterLink v-if="result.seller_id" :to="{path:'/shops',query:{view:'mine'}}" @click="emit('close')">查看店铺 · {{objectLabel(result.shop)}} →</RouterLink><span v-else>所属店铺识别中</span></div>
  </div>
  <div class="add-actions"><span class="muted">加入后全员可查看，也会保存在“我的监控”。<br />无效、重复链接不占额度。</span><button v-if="accepted" type="button" class="plain-button primary-button" :disabled="busy" @click="another">继续添加</button><button v-else class="plain-button primary-button" :disabled="busy||!link.trim()">{{busy?'正在添加…':'加入我的监控'}}</button></div>
 </form>
</ElDialog></template>
