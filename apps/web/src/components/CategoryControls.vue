<script setup lang="ts">
import {computed,defineAsyncComponent,onBeforeUnmount,ref,watch} from 'vue'
import {ElDialog} from 'element-plus'
import 'element-plus/es/components/dialog/style/css'
import {useReadonlyQuery} from '../api/useReadonlyQuery'
import {get} from '../api/request'
import {session} from '../api/workbench'
import {categoryWrite} from '../api/categories'
import type {CategoryList,CategoryMonitorPreview,CategoryMonitorResult} from '../api/types'
const CategoryManager=defineAsyncComponent(()=>import('./CategoryManager.vue'))
const props=defineProps<{category?:string}>()
const emit=defineEmits<{filter:[category:string];changed:[deletedId?:string];options:[items:Array<{id:string;name:string}>]}>()
const list=useReadonlyQuery<CategoryList>(()=>({path:'/api/v1/product-categories'}))
const categories=computed(()=>list.data.value?.items||[])
watch(categories,items=>emit('options',items),{immediate:true})
const selected=computed(()=>categories.value.find(c=>c.id===props.category))
const manageOpen=ref(false),preview=ref<CategoryMonitorPreview|null>(null),result=ref<CategoryMonitorResult|null>(null)
const busy=ref(false),failure=ref('')
let controller:AbortController|undefined
let disposed=false
async function managerChanged(deletedId?:string){await list.refresh();emit('changed',deletedId)}
async function prepare(){
  if(!selected.value||busy.value)return;const id=selected.value.id
  busy.value=true;failure.value='';result.value=null;controller?.abort();controller=new AbortController()
  try{const value=await get<CategoryMonitorPreview>(`/api/v1/product-categories/${id}/monitor-preview`,{},{signal:controller.signal});if(!disposed&&props.category===id)preview.value=value}
  catch(error){if(!disposed&&!(error instanceof DOMException&&error.name==='AbortError'))failure.value=error instanceof Error?error.message:'预览失败'}finally{busy.value=false}
}
async function commit(){
  if(!preview.value||busy.value)return;busy.value=true;failure.value=''
  try{const value=await categoryWrite<CategoryMonitorResult>('POST',`/api/v1/product-categories/${preview.value.category_id}/monitor`,{members_digest:preview.value.members_digest});result.value=value;preview.value=null;emit('changed');await list.refresh()}
  catch(error){failure.value=error instanceof Error?error.message:'加入失败';preview.value=null}finally{busy.value=false}
}
watch(()=>props.category,()=>{controller?.abort();preview.value=null;result.value=null;failure.value=''})
onBeforeUnmount(()=>{disposed=true;controller?.abort()})
</script>
<template><div class="category-controls"><label>商品分类 <select :value="category||''" :disabled="busy" @change="$emit('filter',($event.target as HTMLSelectElement).value)"><option value="">全部</option><option value="none">未分类</option><option v-for="c in categories" :key="c.id" :value="c.id">{{c.name}}</option></select></label><button type="button" v-if="session?.account.role==='operator'&&session.data_mode!=='collected'" class="plain-button" :disabled="list.loading.value||busy||!!list.error.value" @click="manageOpen=true">管理分类 / 归类商品</button><button type="button" v-if="session?.account.role==='operator'&&session.data_mode!=='collected'" class="plain-button" :disabled="!selected||busy||!!list.error.value" @click="prepare()">将此分类全部商品加入监控</button><span v-if="list.error.value" class="failure-text">{{list.error.value.message}} <button type="button" class="text-button" @click="list.refresh()">重试</button></span><span v-if="busy" class="muted">正在处理…</span></div>
  <p v-if="failure" role="alert" class="failure-text">{{failure}}</p><p v-if="result" role="status" class="category-success">{{result.category_name}}：新增监控 {{result.goods_added}} 个，已有 {{result.already_present}} 个，已移除未恢复 {{result.removed_count}} 个。</p>
  <CategoryManager v-if="manageOpen" :categories="categories" :category="category" @close="manageOpen=false" @changed="managerChanged" />
  <ElDialog :model-value="!!preview" title="按分类加入商品监控" width="500px" append-to-body :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" @close="preview=null"><template v-if="preview"><p>“{{preview.category_name}}”分类全部 {{preview.total_count}} 个商品</p><dl><dt>将新增监控</dt><dd>{{preview.goods_added}} 个</dd><dt>已在监控名单</dt><dd>{{preview.already_present}} 个</dd><dt>已移除，保留原状</dt><dd>{{preview.removed_count}} 个</dd></dl><p class="muted">覆盖整个分类，包含当前页外的商品。保留已有监控状态；以后新归类的商品需再次加入。</p><p class="muted">只加入商品名单，不立即更新观测，也不自动加入店铺。</p></template><template #footer><button type="button" class="plain-button" :disabled="busy" @click="preview=null">取消</button><button type="button" class="plain-button primary-button" :disabled="busy||!preview||preview.total_count==='0'" @click="commit()">加入商品监控</button></template></ElDialog>
</template>
