import { createRouter, createWebHistory } from 'vue-router'
import EmptyPage from './EmptyPage.vue'
import OverviewPage from './pages/OverviewPage.vue'
import MonitorPage from './pages/MonitorPage.vue'
import LoginPage from './pages/LoginPage.vue'
import {resetEdition} from './api/edition'
import {session,refreshSession} from './api/workbench'
export const router = createRouter({ history: createWebHistory(), routes: [
  { path: '/', component: OverviewPage },
  { path: '/goods', component: MonitorPage, props: { kind: 'goods' } },
  { path: '/shops', component: MonitorPage, props: { kind: 'shops' } },
  { path: '/login', component: LoginPage },
  { path: '/manage', component: ()=>import('./pages/ManagePage.vue') },
  { path: '/:pathMatch(.*)*', component: EmptyPage, props: { title: '未找到页面', missing: true } },
] })
router.beforeEach(async to=>{if(to.path==='/login')return true;if(!session.value){try{await refreshSession()}catch{return '/login'}}if(to.path==='/manage'&&session.value?.account.role!=='operator')return '/';if(session.value?.account.needs_name)return '/login';return true})
window.addEventListener('workbench-session-expired',()=>{session.value=null;resetEdition();void router.replace('/login')})
