<script setup lang="ts">
import {ref} from 'vue'
import {useRouter} from 'vue-router'
import {friendlyError} from '../api/ux'
import {BRAND_NAME,LOGIN_NOTICE} from '../brand'
import {write,loginStudent,refreshSession,learnerName,setLearnerName} from '../api/workbench'
const operator=ref(false),username=ref('')
const learner=ref(learnerName.value),password=ref(''),busy=ref(false),error=ref(''),router=useRouter()
async function login(){if(busy.value)return;if(!operator.value&&!learner.value.trim()){error.value='请填写学员名称';return}busy.value=true;error.value='';try{if(operator.value)await write('/api/v1/workbench/login',{username:username.value.trim(),password:password.value});else await loginStudent(learner.value.trim(),password.value);setLearnerName(learner.value);await refreshSession();await router.replace(operator.value?'/manage':'/')}catch(e){error.value=friendlyError(e,'暂时无法登录，请检查网络后重试。')}finally{busy.value=false}}
</script>
<template><div class="login-page"><form class="login-panel" @submit.prevent="login"><img src="/brand-logo.png" alt="品牌Logo" width="48" height="48" /><h1>{{BRAND_NAME}}</h1><p class="muted">{{LOGIN_NOTICE}}</p><label v-if="operator">运营账号<input v-model="username" autocomplete="username" required maxlength="64" /></label><label v-else>学员名称<input v-model="learner" autocomplete="nickname" required maxlength="64" placeholder="怎么称呼你" /></label><label>密码<input v-model="password" type="password" autocomplete="current-password" autofocus maxlength="256" required :aria-invalid="!!error" :aria-describedby="error?'login-error':undefined" /></label><p v-if="error" id="login-error" role="alert" class="failure-text">{{error}}</p><button class="plain-button primary-button" :disabled="busy">{{busy?'正在登录…':'登录工作台'}}</button><button type="button" class="text-button" @click="operator=!operator;error=''">{{operator?'学员登录':'运营登录'}}</button></form></div></template>
