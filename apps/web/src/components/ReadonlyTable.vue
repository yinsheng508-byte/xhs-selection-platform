<script setup lang="ts" generic="T extends object">
import { ElTable, ElTableColumn } from 'element-plus'
import 'element-plus/es/components/table/style/css'
import 'element-plus/es/components/table-column/style/css'
defineProps<{rows:T[];rowKey:keyof T & string;columns:Array<{key:keyof T & string;label:string;minWidth?:number;width?:number;align?:'left'|'center'|'right';sortable?:boolean;fixed?:'left'|'right';format?:(value:unknown,row:T)=>string}>; sort?:{prop:string;order:'ascending'|'descending'};maxHeight?:string|number}>()
defineEmits<{sort:[prop:string,order:'ascending'|'descending'|null]}>()
defineSlots<Record<string,(props:any)=>any>>()
</script>
<template><div class="table-scroll"><ElTable :scrollbar-tabindex="0" scrollbar-always-on :data="rows" :row-key="rowKey" :default-sort="sort" :max-height="maxHeight" :key="`${sort?.prop}:${sort?.order}`" size="small" @sort-change="({prop,order})=>$emit('sort',prop??'',order)">
  <ElTableColumn v-for="column in columns" :key="column.key" :prop="column.key" :label="column.label" :min-width="column.minWidth??120" :width="column.width" :align="column.align||'left'" :fixed="column.fixed" :sortable="column.sortable?'custom':false">
    <template #header><slot :name="`header-${column.key}`"><span>{{column.label}}</span></slot></template>
    <template #default="{row}"><slot :name="column.key" :row="row">{{ column.format ? column.format(row[column.key],row) : row[column.key] ?? '—' }}</slot></template>
  </ElTableColumn>
</ElTable></div></template>
