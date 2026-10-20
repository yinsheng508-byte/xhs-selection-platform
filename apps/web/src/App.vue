<script setup lang="ts">
import AppTopNav from './components/AppTopNav.vue'
</script>
<template>
  <AppTopNav v-if="$route.path!=='/login'" />
  <main :class="$route.path==='/login'?'':'workspace'"><RouterView /></main>
</template>
