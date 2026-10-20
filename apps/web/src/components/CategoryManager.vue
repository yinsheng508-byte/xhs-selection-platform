<script setup lang="ts">
import {computed,onBeforeUnmount,ref,watch} from 'vue'
import {ElDrawer,ElDialog} from 'element-plus'
import 'element-plus/es/components/drawer/style/css'
import 'element-plus/es/components/dialog/style/css'
import type {CategoryItem,CategoryGoodsPage,CategoryChangeResult} from '../api/types'
import {categoryWrite} from '../api/categories'
import {createQueryController} from '../api/useReadonlyQuery'
import {get} from '../api/request'
import {formatQuantity,formatValue} from '../api/format'
import CursorPager from './CursorPager.vue'
import QueryState from './QueryState.vue'
import StatusBadge from './StatusBadge.vue'
const props=defineProps<{categories:CategoryItem[];category?:string}>()
const emit=defineEmits<{close:[];changed:[deletedId?:string]}>()
const newName=ref(''),managedId=ref(props.category==='none'?'':props.category||''),editName=ref('')
const managed=computed(()=>props.categories.find(c=>c.id===managedId.value))
watch(()=>props.categories,items=>{if(!items.some(x=>x.id===managedId.value))managedId.value=items[0]?.id||''},{immediate:true})
watch([()=>managed.value?.id,()=>managed.value?.name],()=>editName.value=managed.value?.name||'',{immediate:true})
const search=ref(''),text=ref(''),scope=ref(props.category||''),cursor=ref<string>(),selected=ref<string[]>([])
const assignTo=ref(props.category&&props.category!=='none'?props.category:'')
// This editable selection must not be cleared by a background 60-second poll.
const {data,loading,error,run,cancel}=createQueryController<CategoryGoodsPage>(signal=>get('/api/v1/product-categories/goods',{text:text.value,category:scope.value,cursor:cursor.value,limit:50},{signal}))
watch([text,scope,cursor],()=>void run(true),{immediate:true})
function refresh(){if(cursor.value){cursor.value=undefined;return Promise.resolve()}return run()}
function searchGoods(){if(text.value!==search.value)text.value=search.value;else void refresh()}
onBeforeUnmount(cancel)
watch([text,scope],()=>{cursor.value=undefined;selected.value=[]})
watch(cursor,()=>selected.value=[])
watch(data,()=>selected.value=[])
watch(()=>props.categories,items=>{if(scope.value&&scope.value!=='none'&&!items.some(x=>x.id===scope.value))scope.value='none';if(assignTo.value&&assignTo.value!=='none'&&!items.some(x=>x.id===assignTo.value))assignTo.value=''})
const allSelected=computed(()=>!!data.value?.items.length&&data.value.items.every(x=>selected.value.includes(x.goods_id)))
function selectPage(event:Event){selected.value=(event.target as HTMLInputElement).checked?data.value?.items.map(x=>x.goods_id)||[]:[]}
const busy=ref(false),message=ref(''),failure=ref(''),deleteOpen=ref(false)
const deleteTarget=ref<CategoryItem|null>(null)
function openDelete(){deleteTarget.value=managed.value?{...managed.value}:null;failure.value='';deleteOpen.value=true}
async function mutate(method:'POST'|'PATCH'|'DELETE',path:string,body:unknown,onDone?:()=>void,deletedId?:string){
  if(busy.value)return;busy.value=true;failure.value='';message.value=''
  try {const result=await categoryWrite<CategoryChangeResult>(method,path,body);message.value=`操作完成，涉及 ${result.affected_count} 个商品或分类`;onDone?.();const reset=!!deletedId&&scope.value===deletedId;if(reset){scope.value='none';cursor.value=undefined}emit('changed',deletedId);if(!reset)await refresh()}
  catch(error){failure.value=error instanceof Error?error.message:'操作失败'}finally{busy.value=false}
}
function create(){if(!newName.value.trim())return;void mutate('POST','/api/v1/product-categories',{name:newName.value},()=>newName.value='')}
function rename(){if(!managed.value||!editName.value.trim())return;void mutate('PATCH',`/api/v1/product-categories/${managed.value.id}`,{name:editName.value})}
function remove(){if(!deleteTarget.value)return;const id=deleteTarget.value.id;void mutate('DELETE',`/api/v1/product-categories/${id}`,{},()=>deleteOpen.value=false,id)}
function assign(){if(!assignTo.value||!selected.value.length)return;void mutate('POST','/api/v1/product-categories/assign',{category_id:assignTo.value==='none'?null:assignTo.value,goods_ids:[...selected.value]})}
</script>
<template><ElDrawer :model-value="true" title="商品分类与归类" size="980px" append-to-body :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy" @close="$emit('close')">
  <form class="category-edit-row" @submit.prevent="create"><label>新建分类 <input v-model="newName" maxlength="64" placeholder="例如 PPT、考公" :disabled="busy" /></label><button class="plain-button" :disabled="busy||!newName.trim()">新建</button></form>
  <form v-if="categories.length" class="category-edit-row" @submit.prevent="rename"><label>管理分类 <select v-model="managedId" :disabled="busy"><option v-for="c in categories" :key="c.id" :value="c.id">{{c.name}}（{{c.goods_count}}）</option></select></label><label>分类名称 <input v-model="editName" maxlength="64" :disabled="busy" /></label><button class="plain-button" :disabled="busy||!managed||!editName.trim()">保存名称</button><button type="button" class="text-button" :disabled="busy||!managed" @click="openDelete()">删除分类</button></form>
  <p v-if="message" role="status" class="category-success">{{message}}</p><p v-if="failure" role="alert" class="failure-text">{{failure}}</p>
  <section class="detail-section"><h3>给已采集商品归类</h3><form class="category-edit-row" @submit.prevent="searchGoods()"><label>商品关键词 <input v-model="search" maxlength="256" placeholder="搜索已保存商品" :disabled="busy" /></label><label>当前分类 <select v-model="scope" :disabled="busy"><option value="">全部</option><option value="none">无</option><option v-for="c in categories" :key="c.id" :value="c.id">{{c.name}}</option></select></label><button class="plain-button" :disabled="busy">搜索</button></form>
    <div class="category-edit-row category-selection"><span>已选 {{selected.length}} 个</span><label>归入分类 <select v-model="assignTo" :disabled="busy"><option value="" disabled>选择目标分类</option><option value="none">无</option><option v-for="c in categories" :key="c.id" :value="c.id">{{c.name}}</option></select></label><button class="plain-button primary-button" :disabled="busy||loading||!selected.length||!assignTo" @click="assign()">应用分类</button></div>
    <QueryState :loading="loading" :has-data="!!data" :empty="!data?.items.length" :error="error?.message" @retry="refresh()"><div class="category-goods-scroll"><table class="compact-table category-goods-table"><thead><tr><th><label><input type="checkbox" :checked="allSelected" :indeterminate="!!selected.length&&!allSelected" :disabled="busy||loading" aria-label="选择本页商品" @change="selectPage" /> 本页</label></th><th>商品</th><th>累计 / 价格</th><th>分类</th><th>监控状态</th></tr></thead><tbody><tr v-for="row in data?.items" :key="row.goods_id"><td><input v-model="selected" type="checkbox" :value="row.goods_id" :disabled="busy||loading" :aria-label="`选择${row.title||row.goods_id}`" /></td><td>{{row.title||row.goods_id}}<small>{{row.goods_id}}</small></td><td>{{formatQuantity(row.current_sales,row.sales_precision)}}<small>¥ {{formatValue(row.current_price)}}</small></td><td>{{row.category_name||'无'}}</td><td><StatusBadge v-if="row.monitor_status" :code="row.monitor_status" kind="monitor" /><span v-else class="muted">未加入监控</span></td></tr></tbody></table></div></QueryState>
    <CursorPager v-if="data" :page="data" :loading="loading||busy" @page="value=>cursor=value" />
  </section>
  <ElDialog v-model="deleteOpen" title="删除分类" width="440px" append-to-body :close-on-click-modal="!busy" :close-on-press-escape="!busy" :show-close="!busy"><p>删除“{{deleteTarget?.name}}”后，其商品分类变为“无”。商品、观测和已有监控都会保留。</p><p v-if="failure" role="alert" class="failure-text">{{failure}}</p><template #footer><button class="plain-button" :disabled="busy" @click="deleteOpen=false">取消</button><button class="plain-button primary-button" :disabled="busy" @click="remove()">删除分类</button></template></ElDialog>
</ElDrawer></template>
