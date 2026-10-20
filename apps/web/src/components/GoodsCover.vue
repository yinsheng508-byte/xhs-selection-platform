<script setup lang="ts">
import { computed,onMounted,onUnmounted,ref,watch } from 'vue'
const props=defineProps<{url?:string|null;name?:string|null}>()
defineEmits<{preview:[]}>()
const element=ref<HTMLElement|null>(null),visible=ref(false),failed=ref(false),attempt=ref(0)
let observer:IntersectionObserver|undefined,timer:ReturnType<typeof setTimeout>|undefined
const source=computed(()=>!props.url||!attempt.value?props.url:props.url+(props.url.includes('?')?'&':'?')+'cover_retry='+attempt.value)
function clearRetry(){if(timer!==undefined){clearTimeout(timer);timer=undefined}}
function imageError(){
  if(timer!==undefined)return
  if(attempt.value>=2){failed.value=true;return}
  timer=setTimeout(()=>{timer=undefined;attempt.value++},attempt.value===0?400:1200)
}
watch(()=>props.url,()=>{clearRetry();attempt.value=0;failed.value=false})
onMounted(()=>{
  if(typeof IntersectionObserver==='undefined'){visible.value=true;return}
  observer=new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)){visible.value=true;observer?.disconnect()}},{rootMargin:'100px'})
  if(element.value)observer.observe(element.value)
})
onUnmounted(()=>{clearRetry();observer?.disconnect()})
</script>
<template><button ref="element" class="goods-cover" :disabled="!url||failed||!visible" :aria-label="`预览${name||'商品'}主图`" @click="$emit('preview')">
  <img v-if="url&&!failed&&visible" :src="source||undefined" :alt="name||'商品主图'" width="56" height="56" loading="lazy" decoding="async" @error="imageError" @load="clearRetry" />
  <span v-else class="cover-placeholder" aria-label="暂无主图"><svg width="26" height="30" viewBox="0 0 26 30" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><path d="M5 2h11l6 6v20H5V2Z"/><path d="M16 2v7h6M9 15h9M9 19h9M9 23h5"/></svg></span>
</button></template>
