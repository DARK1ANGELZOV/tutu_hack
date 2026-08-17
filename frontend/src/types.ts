export type TripKind = 'vacation' | 'business'
export type Lineup = 'solo' | 'couple' | 'family_kids' | 'group'

export interface TripContext {
  kind: TripKind
  lineup: Lineup
  priorities: string[]
}

export interface Quote {
  text: string
  author: string
  date: string
  rating: number | null
  segment_label: string
  sentiment: 'pros' | 'cons'
  affinity: number
  source: string
  recency: number
  specificity: number
}

export interface Aspect {
  aspect: string
  label: string
  weight: number
  score: number | null
  public_score: number | null
  pos_mentions: number
  neg_mentions: number
  neg_all_count: number
  neg_share: number
  everyone_neg_share: number
  other_neg_share: number
  baseline_neg_share: number
  is_derived: boolean
  complaint_probability: number | null
  validated: { rho: number; p: number; public_rho: number } | null
  beats_rating: boolean
  quotes: Quote[]
}

export interface ForkItem {
  kind: TripKind
  lineup: Lineup
  label: string
  score: number | null
  delta: number | null
  confidence: 'high' | 'medium' | 'low'
  twins: number
  weak_link: string | null
}

/**
 * Разбор итоговой оценки: приходит с бэкенда готовым.
 *
 * Интерфейс его НЕ пересчитывает. Объяснение, собранное на клиенте из
 * округлённых полей, однажды разойдётся с показанным числом — а весь
 * продукт держится ровно на том, что число можно проверить.
 */
export interface BreakdownStep {
  step: number
  name: string
  explain: string
  formula?: string
  value: number | null
  weakest_aspect?: string | null
  weak_link_size?: number
  typical_weak_link?: number
  direction?: string
  twins_found?: number
  peer_score_after_shrinkage?: number | null
}

export interface Breakdown {
  hotel: string
  public_rating: number | null
  personal_rating: number | null
  steps: BreakdownStep[]
  total: {
    formula: string
    soft_ceiling_note?: string
    before_clipping: number | null
    result: number | null
    matches_shown_value: boolean
  }
  caveats: string[]
}

export interface PublicGap {
  aspect: string
  label: string
  public: number
  personal: number
  gap: number
  weight: number
}

export interface Analysis {
  hotel_id: string
  name: string
  public_rating: number | null
  personal_rating: number | null
  delta: number | null
  confidence: 'high' | 'medium' | 'low'
  twins_count: number
  n_effective: number
  reviews_analysed: number
  aspects: Aspect[]
  risks: Aspect[]           // главные проблемы отеля (частотные)
  personal_risks: Aspect[]  // что бьёт именно по вашему сегменту
  highlights: Aspect[]
  public_gaps: PublicGap[]
  weak_link: number
  weak_link_aspect: string | null
  verdict: string
  breakdown: Breakdown
  fraud: { is_suspicious: boolean; reasons: string[] } | null
  drift: { direction: string; breakpoint: string | null; before: number | null; after: number | null } | null
}

export interface Money { amount: number; currency: string }

export interface HotelCard {
  hotel_id: string
  name: string
  stars: number | null
  address: string | null
  photos: string[]
  public_rating: number | null
  review_count: number | null
  price: Money | null
  room_name: string | null
  free_cancellation: boolean | null
  checkout_url: string | null
  analysis: Analysis | null
  fork: ForkItem[] | null
  error: string | null
  rank?: number
}

export interface SearchResponse {
  session_id: string
  context: TripContext
  results: HotelCard[]
  compute_ms?: number
}

export interface Option { id: string; label: string }
export interface ContextOptions {
  kinds: Option[]
  lineups: Option[]
  priorities: Option[]
}

// --- Влоги -------------------------------------------------------------

/**
 * Звук ролика. `title`/`artist` заполнены, только если звук найден в
 * курируемой библиотеке или уже совпал с чужим роликом. Пустые поля — не
 * недоработка, а честный ответ: интерфейс показывает «Оригинальный
 * звук», как и настоящий TikTok для неопознанной дорожки.
 */
export interface UgcSound {
  id: string
  title: string | null
  artist: string | null
  source: 'library' | 'user' | null
  usage_count: number | null
}

export interface UgcVideo {
  id: string
  city: string | null
  hotel_id: string | null
  hotel_name: string | null
  author: string
  caption: string
  duration_s: number | null
  width: number | null
  height: number | null
  likes: number
  views: number
  is_demo: boolean
  created_at: number
  stream_url: string
  sound: UgcSound | null
}

export interface UgcFeed {
  results: UgcVideo[]
  next_before: number | null
  total: number
}

export interface UgcSoundDetail extends UgcSound {
  videos: { id: string; city: string | null; author: string; caption: string }[]
}

// --- Штурман -------------------------------------------------------------

export type NavigatorProduct = 'hotels' | 'avia' | 'rail' | 'bus' | 'trip'

export interface NavigatorResult {
  product: NavigatorProduct
  product_confidence: number
  product_evidence: { rules: string | null; model: string | null }
  origin: string | null
  origin_guessed: boolean
  destination: string | null
  context: {
    kind: TripKind | null
    lineup: Lineup | null
    priorities: string[]
    budget: number | null
    nights: number | null
  }
  evidence: string[]
  understood_by: { rules: string[]; model: string[]; added_by_model: string[] }
  similarity: { priority: string; similarity: number }[]
  model_enabled: boolean
  summary: string
}
