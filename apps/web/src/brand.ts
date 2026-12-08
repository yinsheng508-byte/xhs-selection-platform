/** 站点名称与登录提示，可在 apps/web/.env.local 中通过 VITE_BRAND_NAME / VITE_LOGIN_NOTICE 自定义。 */
export const BRAND_NAME: string = import.meta.env.VITE_BRAND_NAME || '小红书选品工作台'
export const LOGIN_NOTICE: string = import.meta.env.VITE_LOGIN_NOTICE || '数据仅用于选品学习与交流。'
