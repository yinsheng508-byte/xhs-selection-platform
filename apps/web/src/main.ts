import { createApp } from 'vue'
import App from './App.vue'
import { BRAND_NAME } from './brand'
import { router } from './router'
import './style.css'
document.title = BRAND_NAME
createApp(App).use(router).mount('#app')
