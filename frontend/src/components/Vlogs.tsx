import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { CityInput } from './CityInput'
import type { UgcSoundDetail, UgcVideo } from '../types'

/**
 * Влоги: вертикальная лента роликов, снятых самими путешественниками.
 *
 * Единственный раздел продукта, который не ходит в Tutu MCP вообще —
 * ролики свои, база своя (см. backend/app/db.py). Он работает одинаково
 * онлайн и офлайн, потому что распознавание звука полностью локальное:
 * спектральный отпечаток и сопоставление внутри контейнера, без сети и
 * без стороннего Shazam-сервиса (backend/app/pipeline/audio_fingerprint.py).
 *
 * Про распознавание звука — честно
 * ----------------------------------
 * Настоящую коммерческую фонотеку мы не опознаём: для этого нужна база,
 * которая нам не принадлежит и не может принадлежать за время хакатона.
 * Здесь работает ровно то же ядро, что и у настоящего TikTok в части
 * «Used this sound»: если фоновый звук совпал с курируемой библиотекой —
 * показываем название; если совпал с чужим уже загруженным роликом —
 * показываем «Использует N человек»; если не совпал ни с чем — честно
 * «Оригинальный звук». Мы никогда не подписываем звук наугад.
 */

const LIKED_KEY = 'dvoynik_liked_videos'

function readLiked(): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(LIKED_KEY) ?? '[]'))
  } catch {
    return new Set()
  }
}
function writeLiked(ids: Set<string>) {
  try {
    localStorage.setItem(LIKED_KEY, JSON.stringify([...ids]))
  } catch { /* приватный режим браузера — просто не запоминаем */ }
}

function timeAgo(unixSeconds: number): string {
  const diff = Date.now() / 1000 - unixSeconds
  if (diff < 60) return 'только что'
  if (diff < 3600) return `${Math.floor(diff / 60)} мин назад`
  if (diff < 86400) return `${Math.floor(diff / 3600)} ч назад`
  return `${Math.floor(diff / 86400)} дн назад`
}

/** Одна карточка ролика: сам плеер + подпись + лайк + звук. */
function VideoCard({
  video, active, onGoToCity, onOpenSound,
}: {
  video: UgcVideo
  active: boolean
  onGoToCity?: (city: string) => void
  onOpenSound: (soundId: string) => void
}) {
  const ref = useRef<HTMLVideoElement>(null)
  const [muted, setMuted] = useState(true)
  const [liked, setLiked] = useState(() => readLiked().has(video.id))
  const [likes, setLikes] = useState(video.likes)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (active) {
      el.play().catch(() => { /* автоплей без взаимодействия иногда блокируется — не критично */ })
    } else {
      el.pause()
    }
  }, [active])

  const toggleLike = async () => {
    if (liked) return   // без аккаунтов честнее не давать снимать лайк, чем притворяться, что это возможно
    setLiked(true)
    setLikes((n) => n + 1)
    const store = readLiked(); store.add(video.id); writeLiked(store)
    try {
      const res = await api.ugcLike(video.id)
      setLikes(res.likes)
    } catch {
      // Локальный оптимизм не откатываем: сеть могла моргнуть, а лайк —
      // не то поле, ради которого стоит дёргать счётчик обратно на глазах.
    }
  }

  const soundLabel = video.sound?.title
    ? `${video.sound.title}${video.sound.artist ? ' — ' + video.sound.artist : ''}`
    : 'Оригинальный звук'

  return (
    <div className="vlog-card">
      <video
        ref={ref}
        className="vlog-player"
        src={video.stream_url}
        loop
        muted={muted}
        playsInline
        preload="metadata"
        onClick={() => setMuted((m) => !m)}
      />
      <div className="vlog-overlay">
        <div className="vlog-top">
          {video.is_demo && (
            <span className="vlog-demo-flag" title="Синтетический ролик для показа механизма — не настоящая поездка">
              демо-ролик
            </span>
          )}
          <span className="vlog-mute-hint">{muted ? '🔇 нажмите для звука' : '🔊'}</span>
        </div>
        <div className="vlog-bottom">
          <div className="vlog-info">
            <div className="vlog-author">
              {video.author}
              {video.city && (
                <button
                  className="vlog-city"
                  onClick={(e) => { e.stopPropagation(); onGoToCity?.(video.city!) }}
                  title={`Смотреть отели в городе ${video.city}`}
                >
                  · {video.city}
                </button>
              )}
            </div>
            {video.caption && <div className="vlog-caption">{video.caption}</div>}
            <button
              className="vlog-sound"
              onClick={(e) => { e.stopPropagation(); video.sound && onOpenSound(video.sound.id) }}
            >
              🎵 {soundLabel}
              {video.sound && video.sound.usage_count && video.sound.usage_count > 1 && (
                <span className="vlog-sound-usage"> · {video.sound.usage_count} роликов</span>
              )}
            </button>
            <div className="vlog-meta">{timeAgo(video.created_at)} · {video.views} просмотров</div>
          </div>
          <div className="vlog-actions">
            <button
              className={`vlog-like${liked ? ' on' : ''}`}
              onClick={(e) => { e.stopPropagation(); toggleLike() }}
              disabled={liked}
              title={liked ? 'Вы уже оценили этот ролик' : 'Нравится'}
            >
              {liked ? '❤️' : '🤍'}
              <span>{likes}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

/** Всплывающая карточка звука: кто ещё использует ту же дорожку. */
function SoundPanel({ soundId, onClose }: { soundId: string; onClose: () => void }) {
  const [data, setData] = useState<UgcSoundDetail | null>(null)

  useEffect(() => {
    let cancelled = false
    api.ugcSound(soundId).then((d) => { if (!cancelled) setData(d) }).catch(() => {})
    return () => { cancelled = true }
  }, [soundId])

  return (
    <div className="sound-panel-backdrop" onClick={onClose}>
      <div className="sound-panel" onClick={(e) => e.stopPropagation()}>
        <button className="sound-panel-close" onClick={onClose}>✕</button>
        {!data ? (
          <div className="ev-stat">Загружаем…</div>
        ) : (
          <>
            <div className="panel-title">
              🎵 {data.title ? `${data.title}${data.artist ? ' — ' + data.artist : ''}` : 'Оригинальный звук'}
            </div>
            <p className="bd-why" style={{ margin: '4px 0 12px' }}>
              {data.source === 'library'
                ? 'Найден в курируемой библиотеке «Двойник Originals» — распознан локальным акустическим отпечатком, без обращения к внешним сервисам.'
                : data.usage_count && data.usage_count > 1
                  ? 'Не из библиотеки, но совпал с другими загруженными роликами — та же дорожка встречается ещё где-то.'
                  : 'Не совпал ни с одним известным звуком — честно показываем как оригинальный, а не подбираем случайное название.'}
            </p>
            <div className="micro" style={{ marginBottom: 10 }}>
              Используют этот звук: <b>{data.usage_count ?? 0}</b> {data.usage_count === 1 ? 'ролик' : 'роликов'}
            </div>
            {data.videos.map((v) => (
              <div key={v.id} className="sound-panel-row">
                <b>{v.author}</b>{v.city ? ` · ${v.city}` : ''}
                {v.caption && <span className="micro"> — {v.caption}</span>}
              </div>
            ))}
          </>
        )}
      </div>
    </div>
  )
}

/** Форма загрузки: файл, автор, подпись, город (необязательно). */
function UploadForm({ onDone }: { onDone: (v: UgcVideo) => void }) {
  const [open, setOpen] = useState(false)
  const [file, setFile] = useState<File | null>(null)
  const [author, setAuthor] = useState('')
  const [caption, setCaption] = useState('')
  const [city, setCity] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!file || !author.trim()) { setError('Нужен файл и имя автора'); return }
    setBusy(true); setError(null)
    try {
      const video = await api.ugcUpload({ file, author, caption, city: city || undefined })
      onDone(video)
      setOpen(false); setFile(null); setAuthor(''); setCaption(''); setCity('')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось загрузить ролик')
    } finally {
      setBusy(false)
    }
  }

  if (!open) {
    return (
      <button className="btn-primary vlog-upload-open" onClick={() => setOpen(true)}>
        + Загрузить свой ролик
      </button>
    )
  }

  return (
    <div className="panel vlog-upload">
      <div className="panel-title">Загрузить ролик</div>
      <p className="bd-why" style={{ margin: '0 0 12px' }}>
        До {60} секунд, до {40} МБ. Звук в ролике мы проверим локальным
        акустическим отпечатком — без загрузки куда-либо, кроме нашего сервера.
      </p>
      <div className="control-row">
        <div className="control-group">
          <label className="lbl">Файл</label>
          <input
            className="field" type="file" accept="video/mp4,video/webm,video/quicktime"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </div>
        <div className="control-group">
          <label className="lbl">Автор</label>
          <input className="field" value={author} onChange={(e) => setAuthor(e.target.value)}
                placeholder="Как вас подписать" />
        </div>
        <div className="control-group">
          <label className="lbl">Город (необязательно)</label>
          <CityInput value={city} onChange={setCity} />
        </div>
      </div>
      <div className="control-group" style={{ marginTop: 12 }}>
        <label className="lbl">Подпись</label>
        <input className="field" value={caption} onChange={(e) => setCaption(e.target.value)}
              placeholder="Что на видео" maxLength={280} />
      </div>
      {error && <div className="error" style={{ marginTop: 10 }}>{error}</div>}
      <div className="intent-actions" style={{ marginTop: 14 }}>
        <button className="btn-primary" onClick={submit} disabled={busy}>
          {busy ? 'Анализируем звук…' : 'Опубликовать'}
        </button>
        <button className="chip" onClick={() => setOpen(false)} disabled={busy}>Отмена</button>
      </div>
    </div>
  )
}

export function Vlogs({ onGoToCity }: { onGoToCity?: (city: string) => void }) {
  const [videos, setVideos] = useState<UgcVideo[]>([])
  const [nextBefore, setNextBefore] = useState<number | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [activeId, setActiveId] = useState<string | null>(null)
  const [openSound, setOpenSound] = useState<string | null>(null)
  const containerRef = useRef<HTMLDivElement>(null)

  const load = useCallback(async (before?: number) => {
    setLoading(true); setError(null)
    try {
      const feed = await api.ugcFeed({ limit: 6, before })
      setVideos((prev) => (before ? [...prev, ...feed.results] : feed.results))
      setNextBefore(feed.next_before)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось загрузить ленту')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  // Автоплей карточки, которая большую часть видна во вьюпорте — то самое
  // ощущение вертикальной ленты, а не просто список видео.
  useEffect(() => {
    const root = containerRef.current
    if (!root) return
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0]
        if (visible) setActiveId(visible.target.getAttribute('data-video-id'))
      },
      { root, threshold: [0.6] },
    )
    root.querySelectorAll('[data-video-id]').forEach((el) => observer.observe(el))
    return () => observer.disconnect()
  }, [videos])

  return (
    <>
      <section className="hero">
        <h2>Не отзывы, а глазами. <em>Смотрите, как люди отдыхали на самом деле</em>.</h2>
        <p>
          Короткие ролики от путешественников — и рядом звук, который звучит в
          кадре. Мы его не выдумываем: локальный акустический отпечаток
          сопоставляет дорожку с курируемой библиотекой или с другими
          загруженными роликами. Не совпало — честно «Оригинальный звук».
        </p>
      </section>

      <UploadForm onDone={(v) => setVideos((prev) => [v, ...prev])} />

      {error && <div className="error" style={{ marginTop: 14 }}>{error}</div>}

      {!loading && videos.length === 0 && !error && (
        <div className="panel" style={{ marginTop: 16 }}>
          <div className="panel-title">Пока ни одного ролика</div>
          <p className="bd-why">Будьте первым — загрузите свой выше.</p>
        </div>
      )}

      <div className="vlog-feed" ref={containerRef}>
        {videos.map((v) => (
          <div key={v.id} data-video-id={v.id}>
            <VideoCard
              video={v}
              active={v.id === activeId}
              onGoToCity={onGoToCity}
              onOpenSound={setOpenSound}
            />
          </div>
        ))}
      </div>

      {loading && videos.length === 0 && (
        <div className="vlog-feed">
          {[0, 1].map((i) => <div className="vlog-card skeleton" key={i} />)}
        </div>
      )}

      {nextBefore && (
        <button className="btn-primary" style={{ margin: '16px auto', display: 'block' }}
               onClick={() => load(nextBefore)} disabled={loading}>
          {loading ? 'Загружаем…' : 'Показать ещё'}
        </button>
      )}

      {openSound && <SoundPanel soundId={openSound} onClose={() => setOpenSound(null)} />}
    </>
  )
}
