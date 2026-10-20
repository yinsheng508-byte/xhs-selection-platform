import { get } from './request'
import type { RankingPage } from './types'

// Numeric values are already decimal text from the server-side C3 adapter.
export function getRanking(name: RankingPage['ranking'], after?: string, signal?: AbortSignal) {
  return get<RankingPage>(`/api/v1/rankings/${name}`,{limit:50,after},{signal})
}
