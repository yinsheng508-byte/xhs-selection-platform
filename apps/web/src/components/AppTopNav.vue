<script setup lang="ts">
import {ref} from 'vue'
import {useRouter} from 'vue-router'
import {resetEdition} from '../api/edition'
import {session,write} from '../api/workbench'
import {friendlyError} from '../api/ux'
import {BRAND_NAME} from '../brand'
const router=useRouter(),busy=ref(false),error=ref('')
async function logout(){
 if(busy.value)return
 busy.value=true;error.value=''
 try{await write('/api/v1/workbench/logout');session.value=null;resetEdition();await router.replace('/login')}
 catch(e){error.value=friendlyError(e,'暂时无法退出，请检查网络后重试。')}
 finally{busy.value=false}
}
</script>
<template><header class="app-header"><div class="header-inner"><RouterLink to="/" class="brand"><img src="/brand-logo.png" alt="品牌Logo" width="34" height="34" /><span>{{BRAND_NAME}}</span></RouterLink><nav class="top-nav" aria-label="主导航"><RouterLink to="/">数据概览</RouterLink><RouterLink to="/goods">商品监控</RouterLink><RouterLink to="/shops">店铺监控</RouterLink><RouterLink v-if="session?.account.role==='operator'" to="/manage">数据管理</RouterLink></nav><div class="workspace-label"><span class="account-name" :title="session?.account.username">{{session?.account.username}}</span><button class="text-button" :disabled="busy" @click="logout">{{busy?'正在退出…':'退出'}}</button></div></div><p v-if="error" class="account-error" role="alert">{{error}}</p></header></template>
