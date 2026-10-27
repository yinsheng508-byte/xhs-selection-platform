import {ref} from 'vue'
export const pinnedDataset=ref<string|null>(null)
export const editionRevision=ref(0)
export function selectEdition(id:string){if(id!==pinnedDataset.value){pinnedDataset.value=id;editionRevision.value++}}
export function resetEdition(){pinnedDataset.value=null;editionRevision.value++}
export function editionPath(path:string){return path.startsWith('/api/v1/monitoring/')||path==='/api/v1/workbench/overview'||path==='/api/v1/product-categories'}
