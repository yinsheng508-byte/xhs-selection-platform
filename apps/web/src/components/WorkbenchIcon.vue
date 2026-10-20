<script setup lang="ts">
defineProps<{name:string}>()
</script>
<template><svg class="workbench-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
 <template v-if="name==='goods'"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9M8 5.3l8 4.4"/></template>
 <template v-else-if="name==='shop'"><path d="M4 10v10h16V10M3 10l2-7h14l2 7M9 20v-6h6v6"/><path d="M3 10a3 3 0 0 0 4.5 2.6A3 3 0 0 0 12 10a3 3 0 0 0 4.5 2.6A3 3 0 0 0 21 10"/></template>
 <template v-else-if="name==='update'"><path d="M20 8a8 8 0 1 0 .4 7M20 3v5h-5M12 7v5l3 2"/></template>
 <template v-else-if="name==='growth'"><path d="M4 19V5M4 19h16M8 14l4-4 3 2 5-6M16 6h4v4"/></template>
 <template v-else-if="name==='star'"><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9L12 3Z"/></template>
 <template v-else-if="name==='search'"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/></template>
 <template v-else-if="name==='refresh'"><path d="M20 8a8 8 0 0 0-14-3L3 8m0-5v5h5M4 16a8 8 0 0 0 14 3l3-3m0 5v-5h-5"/></template>
</svg></template>
