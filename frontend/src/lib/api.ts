import type {
  ContextOptions, HotelCard, NavigatorResult, SearchResponse, TripContext,
  UgcFeed, UgcSoundDetail, UgcVideo,
} from '../types'

async function post<T>(url: string, body: unknown): Promise<T> {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }))
    throw new Error(detail.detail ?? `Ошибка ${res.status}`)
  }
  return res.json() as Promise<T>
}

export interface SearchParams {
  city: string
  check_in: string
  check_out: string
  adults: number
  context: TripContext
  limit?: number
  min_rating?: number
}

export const api = {
  health: () =>
    fetch('/api/health').then((r) => r.json()).catch(() => ({ status: 'down' })),

  options: () => fetch('/api/context-options').then((r) => r.json() as Promise<ContextOptions>),

  search: (params: SearchParams) => post<SearchResponse>('/api/search', params),

  /**
   * Streaming search. A cold search can take 17s while every hotel's review
   * corpus is paged in; waiting on the slowest one before showing anything
   * is the difference between "fast" and "broken" on stage. Cards are
   * emitted as they finish.
   *
   * EventSource cannot POST, so we parse the SSE frames off fetch's body
   * stream ourselves.
   */
  searchStream: async (
    params: SearchParams,
    on: {
      start?: (d: { session_id: string; total: number }) => void
      hotel?: (d: { done: number; total: number; card: HotelCard }) => void
      done?: (d: SearchResponse) => void
      error?: (msg: string) => void
    },
    signal?: AbortSignal,
  ) => {
    const res = await fetch('/api/search/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params),
      signal,
    })
    if (!res.ok || !res.body) throw new Error(`Ошибка ${res.status}`)

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })

      // Frames are separated by a blank line; keep any partial tail.
      const frames = buffer.split('\n\n')
      buffer = frames.pop() ?? ''

      for (const frame of frames) {
        let event = 'message'
        let data = ''
        for (const line of frame.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim()
          else if (line.startsWith('data:')) data += line.slice(5).trim()
        }
        if (!data) continue
        const parsed = JSON.parse(data)
        if (event === 'start') on.start?.(parsed)
        else if (event === 'hotel') on.hotel?.(parsed)
        else if (event === 'done') on.done?.(parsed)
        else if (event === 'error') on.error?.(parsed.detail)
      }
    }
  },

  /** Re-rank an existing session. No MCP traffic — pure local arithmetic. */
  /**
   * Поездка целиком. Туров в MCP Туту нет — это композиция из дороги
   * и отеля, и бэкенд возвращает это прямым текстом в поле how_built.
   */
  trip: (params: {
    origin: string; destination: string; depart: string; back: string
    mode: 'rail' | 'avia' | 'bus'; adults: number
    context: TripContext; hotels: number
  }) => post<any>('/api/trip', params),

  rescore: (session_id: string, context: TripContext) =>
    post<SearchResponse>('/api/rescore', { session_id, context }),

  checkout: (session_id: string, hotel_id: string) =>
    post<{ checkout_url: string; kind: string }>(
      `/api/checkout/${session_id}/${hotel_id}`, {},
    ),

  // --- Влоги ---------------------------------------------------------------

  ugcFeed: (params: { city?: string; limit?: number; before?: number } = {}) => {
    const q = new URLSearchParams()
    if (params.city) q.set('city', params.city)
    if (params.limit) q.set('limit', String(params.limit))
    if (params.before) q.set('before', String(params.before))
    return fetch(`/api/ugc/videos?${q}`).then((r) => r.json() as Promise<UgcFeed>)
  },

  /**
   * Загрузка ролика — единственное место в продукте, где мы отправляем
   * файл, а не JSON. Прогресс не отслеживаем через fetch намеренно: у него
   * нет onUploadProgress, а тащить XHR ради одной полоски на хакатон-демо
   * не стоило усложнения — вызывающая сторона просто показывает спиннер.
   */
  ugcUpload: async (params: {
    file: File; author: string; caption?: string
    city?: string; hotelId?: string; hotelName?: string
  }): Promise<UgcVideo> => {
    const form = new FormData()
    form.set('file', params.file)
    form.set('author', params.author)
    if (params.caption) form.set('caption', params.caption)
    if (params.city) form.set('city', params.city)
    if (params.hotelId) form.set('hotel_id', params.hotelId)
    if (params.hotelName) form.set('hotel_name', params.hotelName)

    const res = await fetch('/api/ugc/videos', { method: 'POST', body: form })
    if (!res.ok) {
      const detail = await res.json().catch(() => ({ detail: res.statusText }))
      throw new Error(detail.detail ?? `Ошибка ${res.status}`)
    }
    return res.json()
  },

  ugcLike: (videoId: string) =>
    post<{ id: string; likes: number }>(`/api/ugc/videos/${videoId}/like`, {}),

  ugcSound: (soundId: string) =>
    fetch(`/api/ugc/sounds/${soundId}`).then((r) => r.json() as Promise<UgcSoundDetail>),

  // --- Штурман ---------------------------------------------------------------

  navigate: (text: string) => post<NavigatorResult>('/api/navigator', { text }),
}
