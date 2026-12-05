import RoomCardBadges from '../components/RoomCardBadges';
import { Suspense, lazy, useState, useEffect, useCallback, useId, useMemo, memo, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  Users, ArrowRight, Lock, ListMusic,
  Loader2, RefreshCw, Plus, X, Disc3, Sparkles, History, HeartHandshake,
  Play, Pause, Activity, Search, ShieldCheck, Download, Shuffle, Headphones, LogIn
} from 'lucide-react';
import { createRoom, checkRoom, consumePrefetchedRooms, listRooms, randomMatchRoom } from '../api/meting';
import { useRoomStore } from '../stores/roomStore';
import { useSocket } from '../hooks/useSocket';
import { isHostPageHidden, subscribeHostVisibility } from '../hooks/useVisualRenderPolicy';
import type { MusicSource, RoomSummary, Song } from '../types';
import { usePageSeo } from '../lib/seo';
import { formatDuration, searchAllSongs, songKey } from '../api/music';
import { importPlaylist, searchPlaylists, type PlaylistSearchItem } from '../api/music/playlist';
import { DEFAULT_FM_MODE, getFmModeOptions, getFmSourceLabel } from '../api/music/fmMode';
import { useFavorites } from '../hooks/useFavorites';
import { usePersonalPlayback } from '../hooks/usePersonalPlayback';
import {
  ListeningNavigation, ListeningOverview, ListeningTrackRows, TogetherActions, type ListeningView,
} from '../components/ListeningWorkspace';
import { readListeningHistory } from '../lib/listeningHistory';
import { partitionRoomsByRecent, sortRecentRooms } from '../lib/recentRooms';
import { getStoredRoomPassword, rememberRoomPassword } from '../lib/roomPassword';
import { IMMERSIVE_SCENES, readImmersiveScene, writeImmersiveScene, type ImmersiveScene } from '../lib/immersiveScene';
import { areRoomListsEqual, isLobbyHardLocked, sortLobbyRooms } from '../lib/roomListCompare';
import { resizeCoverUrl } from '../lib/coverUrl';
import { markRoomConfigApplyPending, rememberLatestCreatedRoom } from '../lib/roomConfigCache';
import {
  fetchSiteAnnouncement,
  markSiteAnnouncementSeen,
  shouldAutoShowSiteAnnouncement,
  type SiteAnnouncement,
} from '../lib/siteAnnouncement';
import Tooltip from '../components/Tooltip';
import Toast from '../components/Toast';
import ProductActions from '../components/ProductActions';
import PersonalPlayerDock from '../components/PersonalPlayerDock';

const ClientDownloadModal = lazy(() => import('../components/ClientDownloadModal'));
const MusicContributionModal = lazy(() => import('../components/MusicContributionModal'));
const ListeningDiscovery = lazy(() => import('../components/ListeningDiscovery'));
const ListeningPlaylists = lazy(() => import('../components/ListeningPlaylists'));
const ListeningScene = lazy(() => import('../components/immersive/ListeningScene'));
const SiteAnnouncementPopup = lazy(() => import('../components/SiteAnnouncementPopup'));
const UserGuideTour = lazy(() => import('../components/UserGuideTour'));
import BrandMark from '../components/BrandMark';
import TiltedCard from '../components/react-bits/TiltedCard';
import { getRememberedAdminEntryPath } from '../lib/adminEntryShortcut';
import { markGuideFeatureUsed } from '../lib/userGuide';
import { useSiteFeaturesStore } from '../stores/siteFeaturesStore';
import type { MusicAccountPlatform } from '../lib/musicAccountQr';
import AccountAccess from '../components/AccountAccess';
import { fetchAccountSession, persistAccountNickname } from '../lib/accountAuth';
import { ensureFreshAccountAccess, hasAnonymousAccess } from '../lib/accountAccessSession';
import MyRoomsAccess from '../components/MyRoomsAccess';
import MusicLoading from '../components/MusicLoading';

/** 大厅优先使用 CDN 直链，未解析的封面通过公开图片接口加载 */
function lobbyDirectCoverUrl(pic?: string): string | null {
  const raw = String(pic || '').trim();
  if (!raw) return null;
  if (/^\/api\/rooms\/[A-Za-z0-9_-]{4,64}\/cover(?:\?v=[a-f0-9]{8,32})?$/u.test(raw)) return raw;
  if (!/^https?:\/\//i.test(raw) && !raw.startsWith('/api/meting?')) return null;
  try {
    const parsed = new URL(raw, window.location.origin);
    if (parsed.searchParams.get('type') === 'pic') {
      const server = parsed.searchParams.get('server');
      const id = parsed.searchParams.get('id');
      if (!server || !id) return null;
      return `/api/meting?${new URLSearchParams({ server, type: 'pic', id, size: '96' })}`;
    }
  } catch {
    return null;
  }
  return resizeCoverUrl(raw, 'thumb');
}

const COVER_GRADIENTS = [
  'from-rose-500 to-orange-400',
  'from-sky-500 to-indigo-500',
  'from-violet-500 to-fuchsia-500',
  'from-emerald-500 to-teal-400',
  'from-amber-500 to-red-500',
  'from-cyan-500 to-blue-500',
  'from-pink-500 to-rose-500',
  'from-lime-500 to-emerald-500',
];

const HOME_ROOM_PAGE_SIZE = 60;

function gradientForId(id: string) {
  let hash = 0;
  for (let i = 0; i < id.length; i++) {
    hash = (hash * 31 + id.charCodeAt(i)) >>> 0;
  }
  return COVER_GRADIENTS[hash % COVER_GRADIENTS.length];
}

function EqualizerBars({ className = '' }: { className?: string }) {
  return (
    <span className={`inline-flex items-end gap-[3px] h-3.5 ${className}`}>
      {[0, 1, 2, 3].map((i) => (
        <span
          key={i}
          className="w-[3px] rounded-full bg-current animate-equalizer"
          style={{
            animationDelay: `${i * 0.12}s`,
            animationDuration: `${0.7 + (i % 3) * 0.18}s`,
          }}
        />
      ))}
    </span>
  );
}

/** 大厅封面优先自定义封面，否则展示当前歌曲封面 */
function lobbyCoverUrl(room: Pick<RoomSummary, 'customCoverUrl' | 'currentSong'>): string | null {
  const custom = String(room.customCoverUrl || '').trim();
  if (custom.startsWith('data:image/')) return custom;
  if (custom) {
    const fromCustom = lobbyDirectCoverUrl(custom);
    if (fromCustom) return fromCustom;
  }
  return lobbyDirectCoverUrl(room.currentSong?.pic);
}

const RoomCard = memo(function RoomCard({
  room,
  onJoin,
  guideAnchor = false,
}: {
  room: RoomSummary;
  onJoin: (room: RoomSummary) => void;
  /** 大厅指引高亮用：只标第一张卡片，避免整页列表把遮罩挤没 */
  guideAnchor?: boolean;
}) {
  const isActive = room.isPlaying && room.currentSong;
  const hardLocked = isLobbyHardLocked(room);
  const gradient = gradientForId(room.id);
  const coverUrl = lobbyCoverUrl(room);
  const [coverFailed, setCoverFailed] = useState(false);
  const showCover = Boolean(coverUrl) && !coverFailed;

  useEffect(() => {
    setCoverFailed(false);
  }, [coverUrl]);

  const cardClassName = `group relative w-full text-left rounded-[24px] border overflow-hidden
    ${hardLocked
      ? 'border-white/5 bg-black/40 opacity-60 cursor-not-allowed'
      : 'border-white/10 bg-gradient-to-br from-white/[0.09] to-white/[0.02] shadow-xl shadow-black/40 hover:border-white/25 hover:from-white/[0.14] hover:to-white/[0.04] hover:shadow-2xl hover:shadow-black/70'
    }`;

  const body = (
    <>
      {/* 炫光背景 */}
      {isActive && !hardLocked && (
        <div className={`absolute -top-20 -right-20 w-48 h-48 rounded-full bg-gradient-to-br ${gradient} opacity-[0.08] blur-3xl group-hover:opacity-20 transition-opacity duration-500 pointer-events-none`} />
      )}

      {/* 顶部细亮线，增强边缘立体感 */}
      {!hardLocked && (
        <div className="pointer-events-none absolute inset-x-0 top-0 z-[11] h-px bg-gradient-to-r from-transparent via-white/25 to-transparent" />
      )}


      <div className="relative p-5 sm:p-6" style={{ transformStyle: 'preserve-3d' }}>
        <div className="flex items-center gap-5" style={{ transformStyle: 'preserve-3d' }}>
          {/* 封面区块（倾斜时视差浮起） */}
          <div className="relative flex-shrink-0 transition-transform duration-300 ease-out [transform:translateZ(0)] group-hover:[transform:translateZ(45px)]">
            <div className={`relative w-16 h-16 sm:w-24 sm:h-24 rounded-2xl overflow-hidden bg-gradient-to-br ${gradient} flex items-center justify-center transition-all duration-300 shadow-[0_10px_22px_rgba(0,0,0,0.55),0_2px_5px_rgba(0,0,0,0.5),inset_0_1.5px_0_rgba(255,255,255,0.35),inset_0_-2px_4px_rgba(0,0,0,0.35)] ${hardLocked ? 'grayscale' : 'group-hover:shadow-[0_18px_36px_rgba(0,0,0,0.65),0_3px_7px_rgba(0,0,0,0.5),inset_0_1.5px_0_rgba(255,255,255,0.4),inset_0_-2px_4px_rgba(0,0,0,0.35)] group-hover:scale-105'}`}>
              {showCover && (
                <img
                  key={coverUrl!}
                  src={coverUrl!}
                  alt=""
                  loading="lazy"
                  decoding="async"
                  referrerPolicy="no-referrer"
                  onError={() => setCoverFailed(true)}
                  className="absolute inset-0 h-full w-full object-cover transition-transform duration-500 group-hover:scale-110"
                />
              )}
              {showCover && <div className="absolute inset-0 bg-black/20 pointer-events-none" />}
              {isActive && !hardLocked ? (
                <EqualizerBars className="relative text-white drop-shadow-md scale-110" />
              ) : !showCover ? (
                <Disc3 className={`relative w-8 h-8 sm:w-10 sm:h-10 text-white/90 drop-shadow-md transition-transform duration-500 ${hardLocked ? '' : 'group-hover:rotate-[20deg]'}`} />
              ) : null}
            </div>
            {isActive && !hardLocked && (
              <span className="absolute -bottom-2 -right-2 w-8 h-8 rounded-full bg-[#111] border border-white/10 backdrop-blur-md flex items-center justify-center shadow-xl">
                <Play className="w-3.5 h-3.5 text-netease-red fill-netease-red ml-0.5" />
              </span>
            )}
          </div>

          {/* 信息区块（倾斜时视差浮起） */}
          <div className="min-w-0 flex-1 flex flex-col h-full justify-center transition-transform duration-300 ease-out [transform:translateZ(0)] group-hover:[transform:translateZ(24px)]">
            <div className="flex items-center gap-2.5 mb-1.5 min-h-[3.5rem] sm:min-h-[3.75rem]">
              <h3 className={`min-w-0 flex-1 text-xl sm:text-[22px] font-black tracking-tight break-words whitespace-normal leading-snug line-clamp-2 ${hardLocked ? 'text-white/50' : 'text-emboss'}`}>
                {room.name}
              </h3>
              <RoomCardBadges isOwner={room.isOwner} isAdmin={room.isAdmin} hasPassword={room.hasPassword} hardLocked={Boolean(hardLocked)} />
            </div>

            {room.currentSong ? (
              <div className="min-w-0 max-w-full self-start mt-0.5 rounded-lg bg-black/25 px-2.5 py-1 shadow-[inset_0_1.5px_3px_rgba(0,0,0,0.55),0_1px_0_rgba(255,255,255,0.06)]">
                <p className={`flex items-center gap-1.5 text-[13px] truncate transition-colors ${isActive && !hardLocked ? 'text-white/65' : 'text-white/50'} group-hover:text-white/75`}>
                  {isActive && !hardLocked && (
                    <span className="flex-shrink-0 text-netease-red/80 text-[12px] animate-pulse">♪</span>
                  )}
                  <span className="flex-none max-w-full truncate">{room.currentSong.name}</span>
                  <span className="flex-shrink-0 text-white/25">·</span>
                  <span className="min-w-0 truncate text-white/35 group-hover:text-white/50 transition-colors">{room.currentSong.artist}</span>
                </p>
              </div>
            ) : (
              <p className="self-start mt-0.5 rounded-lg bg-black/25 px-2.5 py-1 shadow-[inset_0_1.5px_3px_rgba(0,0,0,0.55),0_1px_0_rgba(255,255,255,0.06)] text-[13px] text-white/30 italic group-hover:text-white/50 transition-colors">等待点播...</p>
            )}

            <div className="flex items-center gap-2 sm:gap-5 mt-4 pt-3.5 border-t border-black/40 [box-shadow:inset_0_1px_0_rgba(255,255,255,0.08)] transition-colors">
              <div className="flex min-w-0 items-center gap-1.5 sm:gap-2.5">
                <span className="inline-flex flex-shrink-0 items-center gap-1 sm:gap-1.5 whitespace-nowrap rounded-lg px-1.5 sm:px-2 py-1 text-xs font-semibold text-white/55 group-hover:text-white/85 transition-colors bg-gradient-to-b from-white/[0.09] to-white/[0.02] border border-white/10 shadow-[0_2px_4px_rgba(0,0,0,0.45),inset_0_1px_0_rgba(255,255,255,0.12)]">
                  <Users className="w-3.5 h-3.5 flex-shrink-0 text-white/40 group-hover:text-emerald-400 group-hover:scale-110 transition-all duration-300" />
                  {room.userCount}人
                </span>
                <span className="inline-flex flex-shrink-0 items-center gap-1 sm:gap-1.5 whitespace-nowrap rounded-lg px-1.5 sm:px-2 py-1 text-xs font-semibold text-white/55 group-hover:text-white/85 transition-colors bg-gradient-to-b from-white/[0.09] to-white/[0.02] border border-white/10 shadow-[0_2px_4px_rgba(0,0,0,0.45),inset_0_1px_0_rgba(255,255,255,0.12)]">
                  <ListMusic className="w-3.5 h-3.5 flex-shrink-0 text-white/40 group-hover:text-violet-400 group-hover:scale-110 transition-all duration-300" />
                  {room.queueLength}首
                </span>
              </div>
              
              <span className="ml-auto flex-shrink-0">
                {hardLocked ? (
                  <span className="flex items-center gap-1 whitespace-nowrap text-xs text-red-400/60 font-medium">
                    <Lock className="w-3.5 h-3.5" />
                    已上锁
                  </span>
                ) : (
                  <span className="hidden sm:flex items-center gap-1 text-[13px] text-netease-red opacity-0 translate-x-2 group-hover:opacity-100 group-hover:translate-x-0 transition-all duration-300 font-bold">
                    立即加入
                    <ArrowRight className="w-4 h-4 transition-transform duration-300 group-hover:translate-x-0.5" />
                  </span>
                )}
              </span>
            </div>
          </div>
        </div>
      </div>
    </>
  );

  return (
    <TiltedCard
      disabled={hardLocked}
      rotateAmplitude={11}
      scaleOnHover={1.025}
      spotlightColor="rgba(255, 77, 85, 0.2)"
      onClick={() => onJoin(room)}
      data-guide={guideAnchor ? 'home-lobby' : undefined}
      className={cardClassName}
    >
      {body}
    </TiltedCard>
  );
}, (prev, next) => prev.onJoin === next.onJoin
  && prev.guideAnchor === next.guideAnchor
  && areRoomListsEqual([prev.room], [next.room]));

function Modal({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const titleId = useId();
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        className="absolute inset-0 room-feature-scrim backdrop-blur-md transition-opacity"
        onClick={onClose}
        aria-label="关闭"
        tabIndex={-1}
      />
      <div role="dialog" aria-modal="true" aria-labelledby={titleId} onKeyDown={(event) => { if (event.key === 'Escape') onClose(); }} className="room-feature-dialog relative max-h-[calc(100dvh-2rem)] w-full max-w-md overflow-auto rounded-[32px] border border-white/10 shadow-2xl p-5 sm:p-7 animate-fade-in">
        <div className="flex items-center justify-between mb-6">
          <h2 id={titleId} className="text-xl font-bold text-white tracking-tight">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="om-product-more"
          >
            <X size={16} aria-hidden="true" /> 关闭
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

function HomePageSeo() {
  usePageSeo({ path: '/' });
  return null;
}

export default function Home({ embedded = false }: { embedded?: boolean }) {
  const sharedMembershipEnabled = useSiteFeaturesStore((state) => state.sharedMembershipEnabled);
  const qqGroupUrl = useSiteFeaturesStore((state) => state.qqGroupUrl);
  const contributionPlatforms = useMemo<MusicAccountPlatform[]>(
    () => ['netease', 'tencent', 'kugou', 'qishui'],
    [],
  );
  const contributionEnabled = sharedMembershipEnabled && contributionPlatforms.length > 0;
  const navigate = useNavigate();
  const location = useLocation();
  const nickname = useRoomStore((s) => s.nickname);
  const accountId = useRoomStore((s) => s.nicknameAccountId);
  const setNickname = useRoomStore((s) => s.setNicknameDraft);
  const { leaveRoom } = useSocket();
  const {
    favorites, categories, listFavorites, isFavorite, toggleFavorite,
    addCategory, setFavoriteCategory: assignFavoriteCategory,
  } = useFavorites({ useAccountApi: !embedded });
  const player = usePersonalPlayback(embedded ? null : accountId, favorites);
  const [view, setView] = useState<ListeningView>(() => embedded || location.state?.workspaceView === 'lobby' ? 'lobby' : 'home');
  const [keyword, setKeyword] = useState('');
  const [results, setResults] = useState<Song[]>([]);
  const [playlistResults, setPlaylistResults] = useState<PlaylistSearchItem[]>([]);
  const [searchKind, setSearchKind] = useState<'tracks' | 'playlists'>('tracks');
  const [openedSearchPlaylist, setOpenedSearchPlaylist] = useState<PlaylistSearchItem | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState('');
  const searchRequest = useRef<AbortController | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const [favoriteCategory, setFavoriteCategory] = useState<string | null>(null);
  const [categoryOpen, setCategoryOpen] = useState(false);
  const [categorySongKey, setCategorySongKey] = useState('');
  const [categoryTarget, setCategoryTarget] = useState('');
  const [newCategory, setNewCategory] = useState('');
  const [categorySaving, setCategorySaving] = useState(false);
  const [categoryError, setCategoryError] = useState('');
  const startingTogether = useRef(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [inviteStarting, setInviteStarting] = useState(false);
  const [queueOpen, setQueueOpen] = useState(false);
  const [favoriteSaving, setFavoriteSaving] = useState(false);
  const [fmOpen, setFmOpen] = useState(false);
  const [fmSource, setFmSource] = useState<MusicSource>('netease');
  const [fmMode, setFmMode] = useState(DEFAULT_FM_MODE);
  const [immersive, setImmersive] = useState(false);
  const [scene, setScene] = useState<ImmersiveScene>(readImmersiveScene);
  const history = useMemo(() => readListeningHistory(accountId), [accountId, player.current, player.playing]);

  useEffect(() => {
    if (embedded) return;
    if (accountId) void listFavorites();
    setFavoriteCategory(null);
  }, [accountId, embedded, listFavorites]);
  useEffect(() => () => searchRequest.current?.abort(), []);

  const initialPrefetchedRooms = useMemo(() => consumePrefetchedRooms(), []);
  const [rooms, setRooms] = useState<RoomSummary[]>(() => initialPrefetchedRooms ?? []);
  const [roomListLimit, setRoomListLimit] = useState(HOME_ROOM_PAGE_SIZE);
  const [roomsLoading, setRoomsLoading] = useState(() => initialPrefetchedRooms === null);
  const [actionLoading, setActionLoading] = useState(false);
  const [matchLoading, setMatchLoading] = useState(false);
  const [adminEntryPath] = useState(() => getRememberedAdminEntryPath());
  const [error, setError] = useState('');
  const [matchError, setMatchError] = useState('');

  const [showCreate, setShowCreate] = useState(false);
  const [showJoin, setShowJoin] = useState(false);
  const [createRoomName, setCreateRoomName] = useState('');
  const [createPassword, setCreatePassword] = useState('');
  const [joinCode, setJoinCode] = useState('');
  const [joinPassword, setJoinPassword] = useState('');
  const [modalError, setModalError] = useState('');
  const [toast, setToast] = useState<{ message: string; type: 'success' | 'error' } | null>(null);
  const [downloadModalOpen, setDownloadModalOpen] = useState(false);
  const [contributionOpen, setContributionOpen] = useState(false);
  const [siteAnnouncement, setSiteAnnouncement] = useState<SiteAnnouncement | null>(null);
  const [siteAnnouncementOpen, setSiteAnnouncementOpen] = useState(false);
  const [accountPanelOpen, setAccountPanelOpen] = useState(false);

  const requireHomeAccount = useCallback(async () => {
    try {
      if (await fetchAccountSession()) {
        await persistAccountNickname();
        return true;
      }
      if (hasAnonymousAccess()) return true;
      window.dispatchEvent(new Event('openmusic:account-auth-required'));
    } catch (reason) {
      setToast({ message: reason instanceof Error ? reason.message : '账户状态暂不可用，请重试', type: 'error' });
    }
    return false;
  }, []);

  const openRoomDialog = async (kind: 'create' | 'join') => {
    if (!await requireHomeAccount()) return;
    setError('');
    setModalError('');
    if (kind === 'create') setShowCreate(true);
    else setShowJoin(true);
    markGuideFeatureUsed(kind === 'create' ? 'home-create' : 'home-join');
  };

  const roomsFetchSeq = useRef(0);
  const roomsRef = useRef(rooms);
  roomsRef.current = rooms;
  const fetchRooms = useCallback(async (silent = false) => {
    const seq = ++roomsFetchSeq.current;
    if (!silent) setRoomsLoading(true);

    const maxAttempts = silent ? 2 : 3;
    let succeeded = false;

    try {
      for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
        try {
          const data = await listRooms();
          if (seq !== roomsFetchSeq.current) return;
          setRooms((prev) => (areRoomListsEqual(prev, data) ? prev : data));
          setError('');
          succeeded = true;
          break;
        } catch {
          if (seq !== roomsFetchSeq.current) return;
          if (attempt < maxAttempts - 1) {
            await new Promise((resolve) => setTimeout(resolve, 350 * (attempt + 1)));
            if (seq !== roomsFetchSeq.current) return;
          }
        }
      }

      if (seq !== roomsFetchSeq.current) return;
      if (!succeeded) {
        // 手动/首屏失败才提示；已有列表时轮询失败保持静默
        if (!silent || roomsRef.current.length === 0) {
          setError('房间列表加载失败，请重试');
        }
      }
    } finally {
      if (seq === roomsFetchSeq.current) {
        setRoomsLoading(false);
      }
    }
  }, []);

  const directoryAccount = useRef(accountId);
  useEffect(() => {
    if (directoryAccount.current === accountId) return;
    directoryAccount.current = accountId;
    setRooms([]);
    void fetchRooms();
  }, [accountId, fetchRooms]);

  useEffect(() => {
    if (!embedded && useRoomStore.getState().room) {
      leaveRoom();
    }
  }, [embedded, leaveRoom]);

  useEffect(() => {
    if (initialPrefetchedRooms === null) {
      void fetchRooms();
    }
    const POLL_MS = 8000;
    const timer = setInterval(() => {
      if (isHostPageHidden()) return;
      void fetchRooms(true);
    }, POLL_MS);
    const onVisible = () => {
      if (!isHostPageHidden()) void fetchRooms(true);
    };
    const unsubscribeVisibility = subscribeHostVisibility(onVisible);
    return () => {
      roomsFetchSeq.current += 1;
      clearInterval(timer);
      unsubscribeVisibility();
    };
  }, [fetchRooms, initialPrefetchedRooms]);

  // 空闲后再预热热歌榜 / Room chunk，避免与首屏房间列表抢带宽
  useEffect(() => {
    if (embedded) return;
    let cancelled = false;
    const warm = () => {
      if (cancelled) return;
      void ensureFreshAccountAccess()
        .then((authenticated) => authenticated && !cancelled ? import('../api/music/toplist').then((m) => m.getNeteaseHotToplist(200)) : undefined)
        .catch(() => {});
      void import('../pages/Room')
        .then(({ preloadRoomShell }) => preloadRoomShell())
        .catch(() => undefined);
    };
    const ric = typeof window !== 'undefined'
      ? (window as Window & { requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number }).requestIdleCallback
      : undefined;
    const idleId = ric ? ric(warm, { timeout: 2500 }) : 0;
    const timeoutId = ric ? 0 : window.setTimeout(warm, 1200);
    return () => {
      cancelled = true;
      const cic = (window as Window & { cancelIdleCallback?: (id: number) => void }).cancelIdleCallback;
      if (idleId && cic) cic(idleId);
      if (timeoutId) window.clearTimeout(timeoutId);
    };
  }, [embedded]);

  useEffect(() => {
    if (embedded) return;
    let cancelled = false;
    void fetchSiteAnnouncement().then((announcement) => {
      if (cancelled || !announcement) return;
      setSiteAnnouncement(announcement);
      if (shouldAutoShowSiteAnnouncement(announcement)) {
        setSiteAnnouncementOpen(true);
      }
    }).catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [embedded]);

  const handleCloseSiteAnnouncement = useCallback(() => {
    if (siteAnnouncement?.id) {
      markSiteAnnouncementSeen(siteAnnouncement.id);
    }
    setSiteAnnouncementOpen(false);
  }, [siteAnnouncement?.id]);

  const goToRoom = (roomId: string, password?: string, quick = false) => {
    const currentRoom = useRoomStore.getState().room;
    if (currentRoom && currentRoom.id.toUpperCase() !== roomId.toUpperCase()) {
      void leaveRoom();
    }
    navigate({ pathname: `/room/${roomId}`, search: quick ? '?listen=1' : '' }, { state: password ? { password } : undefined });
  };

  const selectView = (next: ListeningView) => {
    if (next !== 'search') searchRequest.current?.abort();
    setView(next);
  };

  const startListening = (selection: Song | Song[], context?: Song[]) => {
    if (!accountId) {
      window.dispatchEvent(new Event('openmusic:account-auth-required'));
      return;
    }
    markGuideFeatureUsed('home-listening');
    player.select(selection, context);
  };

  const findMusic = () => {
    selectView('discover');
    searchInput.current?.focus();
  };

  const saveCurrentFavorite = async () => {
    if (!player.current || favoriteSaving) return;
    setFavoriteSaving(true);
    try {
      const result = await toggleFavorite(player.current);
      if (!result.success) setToast({ message: result.error, type: 'error' });
    } finally {
      setFavoriteSaving(false);
    }
  };

  const openCategoryEditor = () => {
    const first = favorites.find((song) => favoriteCategory === null || (song.category || '') === favoriteCategory);
    setCategorySongKey(first ? songKey(first) : '');
    setCategoryTarget(first?.category || '');
    setNewCategory('');
    setCategoryError('');
    setCategoryOpen(true);
  };

  const saveCategory = async () => {
    if (!accountId || categorySaving) return;
    const song = favorites.find((item) => songKey(item) === categorySongKey);
    const name = newCategory.trim();
    if (!song && !name) return;
    setCategorySaving(true);
    setCategoryError('');
    try {
      let target = categoryTarget;
      if (name) {
        const added = await addCategory(name);
        if (!added.success) throw new Error(added.error || '创建分类失败');
        target = added.category || name;
        setNewCategory('');
        setCategoryTarget(target);
      }
      if (song) {
        const changed = await assignFavoriteCategory(song, target);
        if (!changed.success) throw new Error(changed.error || '更新收藏分类失败');
      }
      if (favoriteCategory !== null) setFavoriteCategory(target);
      setCategoryOpen(false);
    } catch (reason) {
      setCategoryError(reason instanceof Error ? reason.message : '更新收藏分类失败');
    } finally {
      setCategorySaving(false);
    }
  };

  const startTogether = async () => {
    if (startingTogether.current) return;
    if (!accountId) {
      setInviteOpen(false);
      window.dispatchEvent(new Event('openmusic:account-auth-required'));
      return;
    }
    startingTogether.current = true;
    setInviteStarting(true);
    try {
      const password = crypto.randomUUID().slice(0, 12);
      const room = await createRoom('一起听', password, { quickPlayback: player.snapshot() });
      rememberRoomPassword(room.id, password, accountId);
      navigate(`/room/${room.id}?listen=1`, {
        state: { password, inviteOnEnter: true },
      });
    } catch (reason) {
      setToast({ message: reason instanceof Error ? reason.message : '无法发起一起听，请稍后重试', type: 'error' });
    } finally {
      startingTogether.current = false;
      setInviteStarting(false);
    }
  };

  const submitSearch = async (kind = searchKind, playlist?: PlaylistSearchItem) => {
    const term = keyword.trim();
    if (!term) return;
    searchRequest.current?.abort();
    const controller = new AbortController();
    searchRequest.current = controller;
    setView('search');
    setSearchKind(kind);
    setOpenedSearchPlaylist(playlist ?? null);
    setSearchError('');
    setResults([]);
    if (!playlist) setPlaylistResults([]);
    setSearching(true);
    try {
      if (playlist) {
        const result = await importPlaylist(playlist.platform, playlist.id);
        if (!controller.signal.aborted) setResults(result.songs);
      } else if (kind === 'playlists') {
        const result = await searchPlaylists(term, 1, 24);
        if (!controller.signal.aborted) setPlaylistResults(result.playlists);
      } else {
        const songs = await searchAllSongs(term, undefined, { signal: controller.signal });
        if (!controller.signal.aborted) setResults(songs);
      }
    } catch (reason) {
      if (!controller.signal.aborted) setSearchError(reason instanceof Error ? reason.message : '搜索失败，请重试');
    } finally {
      if (!controller.signal.aborted) setSearching(false);
    }
  };

  const handleCreate = async () => {
    if (!await requireHomeAccount()) return;
    setActionLoading(true);
    setError('');
    setMatchError('');
    setModalError('');
    const pwd = createPassword.trim();
    if (pwd && pwd.length < 4) {
      setModalError('房间密码至少 4 位');
      setActionLoading(false);
      return;
    }
    try {
      const room = await createRoom(createRoomName, createPassword);
      rememberLatestCreatedRoom(room.id);
      markRoomConfigApplyPending(room.id);
      setShowCreate(false);
      setCreateRoomName('');
      setCreatePassword('');
      goToRoom(room.id, pwd || undefined);
    } catch (err) {
      const msg = err instanceof Error ? err.message.trim() : '';
      if (msg.startsWith('你创建房间有点频繁啦') || msg.startsWith('刚刚已经创建过房间啦')) {
        setModalError('');
        setToast({ message: msg, type: 'error' });
      } else {
        setModalError(msg || '创建房间失败，请重试');
      }
    } finally {
      setActionLoading(false);
    }
  };

  const handleRandomMatch = async () => {
    if (matchLoading) return;
    if (!await requireHomeAccount()) return;
    setMatchLoading(true);
    setError('');
    setMatchError('');
    setModalError('');
    try {
      const room = await randomMatchRoom();
      goToRoom(room.id);
    } catch (err) {
      const msg = err instanceof Error ? err.message.trim() : '';
      setMatchError(msg || '暂时没有可随机加入的公开房间');
      void fetchRooms(true);
    } finally {
      setMatchLoading(false);
    }
  };

  const handleJoinByCode = async () => {
    if (!await requireHomeAccount()) return;
    const code = joinCode.trim().toUpperCase();
    if (!code) {
      setModalError('请输入房间号');
      return;
    }
    setActionLoading(true);
    setError('');
    setMatchError('');
    setModalError('');
    try {
      const result = await checkRoom(code);
      if (!result.exists) {
        setModalError('房间不存在，请检查房间号');
        return;
      }
      setShowJoin(false);
      setJoinCode('');
      setJoinPassword('');
      goToRoom(code, joinPassword.trim() || undefined);
    } catch {
      setModalError('加入房间失败，请重试');
    } finally {
      setActionLoading(false);
    }
  };

  const handleRoomCardClick = useCallback(async (room: RoomSummary) => {
    if (!await requireHomeAccount()) return;
    setError('');
    setMatchError('');
    const storedPassword = getStoredRoomPassword(room.id, accountId);
    if (room.hasPassword && !storedPassword) {
      navigate(`/room/${room.id}`, { state: { hasPassword: true } });
      return;
    }
    goToRoom(room.id, storedPassword);
  }, [accountId, navigate, requireHomeAccount]);

  const { recent: recentRooms, others: otherRooms } = useMemo(() => {
    const { recent, others } = partitionRoomsByRecent(rooms);
    return {
      recent: sortRecentRooms(recent),
      others: sortLobbyRooms(others),
    };
  }, [rooms]);
  const visibleOtherRooms = useMemo(
    () => otherRooms.slice(0, roomListLimit),
    [otherRooms, roomListLimit],
  );

  useEffect(() => {
    setRoomListLimit(HOME_ROOM_PAGE_SIZE);
  }, [otherRooms]);

  const inputCls =
    'home-modal-input w-full rounded-2xl px-5 py-3.5 text-white text-[15px] caret-white placeholder:text-white/30 outline-none border border-white/10 bg-[#1a1a1a] focus:border-netease-red/60 transition-[border-color] duration-200';
  const inLibrary = view === 'favorite' || view === 'playlists' || view === 'recent';

  return (
    <div className="om-product-home om-workspace-shell h-full" data-embedded={embedded || undefined}>
      {!embedded && <HomePageSeo />}
      {!embedded && <aside className="om-workspace-rail">
        <button type="button" className="om-workspace-brand" onClick={() => selectView('home')}>
          <BrandMark className="h-9 w-9 shrink-0" /> OpenMusic
        </button>
        <ListeningNavigation view={view} onSelect={selectView} />
      </aside>}
      {!embedded && <header className="om-product-home-header om-workspace-topbar relative z-30">
        <div className="mx-auto flex max-w-[1760px] flex-wrap items-center justify-between gap-x-3 gap-y-2">
          <div className="flex min-w-0 items-center gap-2.5">
            <BrandMark className="om-workspace-mobile-brand h-8 w-8 shrink-0" />
            <form className="om-workspace-search" role="search" onSubmit={(event) => { event.preventDefault(); void submitSearch(); }}>
              <Search size={17} aria-hidden="true" />
              <input ref={searchInput} type="search" value={keyword} onChange={(event) => setKeyword(event.target.value)} aria-label="搜索歌曲或歌手" placeholder="搜歌曲、歌手或歌单" maxLength={100} />
              <button type="submit">搜索</button>
            </form>
            <div data-home-primary-actions className="flex items-center gap-1.5 sm:gap-2">
              <AccountAccess
                allowAutoPrompt={false}
                showSignupLabel
                onOpenChange={setAccountPanelOpen}
              />
            </div>
          </div>

          <div className={`flex items-center gap-2 sm:gap-2.5 ${qqGroupUrl ? 'max-[359px]:ml-auto' : ''}`}>
            <div className="flex items-center gap-1.5 sm:gap-2">
              <ProductActions onImmersive={player.current ? () => setImmersive(true) : undefined} onInvite={() => setInviteOpen(true)} />
              <div className="home-header-aux hidden items-center gap-1.5 md:flex">
              <Tooltip content="下载客户端">
                <button type="button" onClick={() => setDownloadModalOpen(true)} className="om-product-more">
                  <Download size={16} aria-hidden="true" /> 下载客户端
                </button>
              </Tooltip>
              {qqGroupUrl && (
                <Tooltip content="加入 QQ 群">
                  <a href={qqGroupUrl} target="_blank" rel="noopener noreferrer" className="om-product-more">
                    <svg viewBox="0 0 1024 1024" className="h-5 w-5" fill="currentColor" aria-hidden="true">
                      <path d="M824.8 613.2c-16-51.4-34.4-94.6-62.7-165.3C766.5 262.2 689.3 112 511.5 112 331.7 112 256.2 265.2 261 447.9c-28.4 70.8-46.7 113.7-62.7 165.3-34 109.5-23 154.8-14.6 155.8 18 2.2 70.1-82.4 70.1-82.4 0 49 25.2 112.9 79.8 159-26.4 8.1-85.7 29.9-71.6 53.8 11.4 19.3 196.2 12.3 249.5 6.3 53.3 6 238.1 13 249.5-6.3 14.1-23.8-45.3-45.7-71.6-53.8 54.6-46.2 79.8-110.1 79.8-159 0 0 52.1 84.6 70.1 82.4 8.5-1.1 19.5-46.4-14.5-155.8z" />
                    </svg>
                    加入 QQ 群
                  </a>
                </Tooltip>
              )}
              {adminEntryPath && (
                <Tooltip content="管理后台（仅本机可见）">
                  <a href={adminEntryPath} className="om-product-more">
                    <ShieldCheck size={16} aria-hidden="true" /> 管理后台
                  </a>
                </Tooltip>
              )}
              </div>
              {contributionEnabled && (
                <button type="button" onClick={() => setContributionOpen(true)} className="om-product-membership">
                  <HeartHandshake size={17} aria-hidden="true" />
                  共享会员
                </button>
              )}
            </div>
          </div>
        </div>
      </header>}

      <main className="om-workspace-main custom-scrollbar">
        {inLibrary && (
          <>
            <div className="om-workspace-heading"><h1>音乐库</h1></div>
            <div className="om-workspace-library-tabs" role="group" aria-label="音乐库栏目">
              <button type="button" aria-pressed={view === 'favorite'} onClick={() => selectView('favorite')}>收藏</button>
              <button type="button" aria-pressed={view === 'playlists'} onClick={() => selectView('playlists')}>歌单</button>
              <button type="button" aria-pressed={view === 'recent'} onClick={() => selectView('recent')}>播放历史</button>
            </div>
          </>
        )}
        {view === 'home' ? (
          <ListeningOverview
            current={player.current} playing={player.playing} queue={player.songs.slice(player.currentIndex + 1)} favorites={favorites} recent={history}
            onStart={findMusic}
            onToggle={() => { void player.toggle(); }}
            onPlay={(song) => startListening(song)}
            onFavorites={() => selectView('favorite')}
            onRecent={() => selectView('recent')}
            onQuick={() => setInviteOpen(true)}
            onLobby={() => selectView('lobby')}
            lobbyTitle="房间大厅"
            action={player.current && <button className="om-product-more" type="button" onClick={() => setImmersive(true)}>沉浸播放</button>}
            discovery={accountId && <Suspense fallback={null}><ListeningDiscovery compact onPlay={startListening} /></Suspense>}
            status="自己听"
          />
        ) : view === 'discover' ? (
          <Suspense fallback={<MusicLoading label="正在加载发现" inline />}>
            <ListeningDiscovery onPlay={startListening} />
          </Suspense>
        ) : view === 'together' ? (
          <>
            <div className="om-workspace-heading"><h1>一起听</h1></div>
            <TogetherActions onQuick={() => setInviteOpen(true)} onLobby={() => selectView('lobby')} lobbyTitle="房间大厅" />
          </>
        ) : view === 'search' ? (
          <>
            <div className="om-workspace-heading"><h1>搜索结果</h1></div>
            <div className="om-workspace-filters" aria-label="搜索类型">
              <button type="button" aria-pressed={searchKind === 'tracks'} onClick={() => void submitSearch('tracks')}>歌曲</button>
              <button type="button" aria-pressed={searchKind === 'playlists'} onClick={() => void submitSearch('playlists')}>歌单</button>
            </div>
            <section className="om-workspace-panel">
              {openedSearchPlaylist && (
                <div className="om-workspace-panel-heading"><h2>{openedSearchPlaylist.name}</h2><button type="button" onClick={() => void submitSearch('playlists')}>返回结果</button></div>
              )}
              {searching ? <p className="om-workspace-placeholder" role="status">搜索中…</p>
                : searchError ? <p className="om-workspace-placeholder" role="alert">{searchError}</p>
                : searchKind === 'playlists' && !openedSearchPlaylist ? (
                  playlistResults.length ? playlistResults.map((playlist) => (
                    <button key={`${playlist.platform}:${playlist.id}`} className="om-workspace-action" type="button" onClick={() => void submitSearch('playlists', playlist)}>
                      <ListMusic size={16} aria-hidden="true" /><span><strong>{playlist.name}</strong><small>{playlist.creatorName}</small></span>
                    </button>
                  )) : <p className="om-workspace-placeholder">没有找到歌单，试试其他关键词</p>
                )
                : <ListeningTrackRows songs={results} empty="没有找到歌曲，试试其他关键词" onPlay={(song) => startListening(song, results.slice(results.indexOf(song) + 1))} />}
            </section>
          </>
        ) : view === 'favorite' ? (
          <>
            <div className="om-workspace-filters" aria-label="收藏分类">
              <button type="button" aria-pressed={favoriteCategory === null} onClick={() => setFavoriteCategory(null)}>全部收藏</button>
              <button type="button" aria-pressed={favoriteCategory === ''} onClick={() => setFavoriteCategory('')}>未分类</button>
              {categories.map((category) => <button key={category} type="button" aria-pressed={favoriteCategory === category} onClick={() => setFavoriteCategory(category)}>{category}</button>)}
              {accountId && <button type="button" onClick={openCategoryEditor}>整理分类</button>}
            </div>
            <section className="om-workspace-panel">
              <ListeningTrackRows songs={favoriteCategory === null ? favorites : favorites.filter((song) => (song.category || '') === favoriteCategory)} empty={accountId ? '此分类目前没有歌曲' : '登录后可查看收藏与分类'} onPlay={(song) => startListening(song, favorites.filter((item) => favoriteCategory === null || (item.category || '') === favoriteCategory))} />
            </section>
          </>
        ) : view === 'playlists' ? (
          <Suspense fallback={<MusicLoading label="正在加载歌单" inline />}>
            <ListeningPlaylists
              key={accountId || 'signed-out'} accountId={accountId} favorites={favorites}
              showHeading={false}
              onLogin={() => window.dispatchEvent(new Event('openmusic:account-auth-required'))}
              onPlay={startListening}
              onPlayAll={startListening}
              onRoam={(songs) => { player.setMode('shuffle-loop'); startListening(songs); }}
            />
          </Suspense>
        ) : view === 'recent' ? (
          <section className="om-workspace-panel"><ListeningTrackRows songs={history} empty="还没有播放记录" onPlay={(song) => startListening(song, history)} /></section>
        ) : (
          <div>
            <section className="mb-7 sm:mb-9">
              <div className="om-workspace-heading"><h1>房间大厅</h1>
                <button type="button" data-guide="home-create" onClick={() => void openRoomDialog('create')} className="om-workspace-primary">
                  <Plus className="h-4 w-4" aria-hidden="true" /> 创建房间
                </button>
              </div>
              <div className="om-product-home-toolbar mt-3 flex flex-wrap items-center gap-2">
                <label data-guide="home-nickname" className="min-w-0 flex-1">
                  <span className="sr-only">我的昵称</span>
                  <input
                    type="text"
                    value={nickname}
                    maxLength={20}
                    placeholder="我的昵称"
                    className="om-product-home-surface h-10 w-full rounded-xl border px-3 text-sm"
                    onChange={(event) => {
                      setNickname(event.target.value);
                      setError('');
                      if (event.target.value.trim()) markGuideFeatureUsed('home-nickname');
                    }}
                    onBlur={() => {
                      void persistAccountNickname().catch((reason) => {
                        setToast({ message: reason instanceof Error ? reason.message : '昵称保存失败，请稍后重试', type: 'error' });
                      });
                    }}
                  />
                </label>
                <MyRoomsAccess showInWorkspace />
                <button data-guide="home-join" type="button" onClick={() => void openRoomDialog('join')} className="om-product-home-surface inline-flex h-10 items-center gap-1.5 whitespace-nowrap rounded-xl border px-3 text-xs font-medium">
                  <LogIn size={15} aria-hidden="true" /> 加入房间
                </button>
                <button
                  data-guide="home-match"
                  type="button"
                  disabled={matchLoading}
                  onClick={() => { markGuideFeatureUsed('home-match'); void handleRandomMatch(); }}
                  className="om-product-home-surface inline-flex h-10 items-center gap-1.5 whitespace-nowrap rounded-xl border px-3 text-xs font-medium disabled:opacity-60"
                >
                  {matchLoading ? <Loader2 size={15} className="animate-spin" /> : <Shuffle size={15} aria-hidden="true" />}
                  随机匹配
                </button>
              </div>
            {error && rooms.length > 0 && (
              <div className="mt-4 flex items-center gap-2 px-5 py-3 rounded-full bg-red-500/10 border border-red-500/20 text-red-400 text-sm animate-fade-in">
                <Activity className="w-4 h-4 shrink-0" />
                <span className="flex-1 min-w-0">{error}</span>
                <button
                  type="button"
                  onClick={() => void fetchRooms()}
                  disabled={roomsLoading}
                  className="shrink-0 text-red-300 hover:text-white underline-offset-2 hover:underline disabled:opacity-50"
                >
                  重试
                </button>
                <button
                  type="button"
                  aria-label="关闭提示"
                  onClick={() => setError('')}
                  className="shrink-0 p-0.5 rounded-full text-red-400/70 hover:text-white hover:bg-white/10 transition-colors"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            )}

            {matchError && (
              <div className="mt-4 flex items-center gap-2 px-5 py-3 rounded-full bg-white/[0.06] border border-white/10 text-white/70 text-sm animate-fade-in">
                <Shuffle className="w-4 h-4 shrink-0 text-netease-red/80" />
                <span className="flex-1 min-w-0">{matchError}</span>
                <button
                  type="button"
                  aria-label="关闭提示"
                  onClick={() => setMatchError('')}
                  className="shrink-0 p-0.5 rounded-full text-white/50 hover:text-white hover:bg-white/10 transition-colors"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            )}
          </section>

          {/* 房间列表区（突出显示，变宽） */}
          <button type="button" onClick={() => setDownloadModalOpen(true)} className="mb-2 inline-flex min-h-10 items-center gap-1.5 text-xs font-medium md:hidden">
            <Download size={15} aria-hidden="true" /> 下载客户端
          </button>
          <div id="room-lobby" className="flex items-center justify-between gap-2 mb-4 pb-2">
            <h2 className="om-product-home-section-title text-2xl sm:text-3xl font-bold tracking-tight flex items-center gap-3">
              在线房间
              {rooms.length > 0 && (
                <span className="om-product-home-section-body text-xs font-medium px-2 py-1 rounded-full align-middle">
                  {rooms.length} 个房间
                </span>
              )}
            </h2>
            <button
              type="button"
              onClick={() => void fetchRooms()}
              disabled={roomsLoading}
              aria-label="刷新房间列表"
              className="om-product-home-surface group flex items-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium border transition-all disabled:opacity-50"
            >
              <RefreshCw className={`w-4 h-4 group-hover:rotate-180 transition-transform duration-500 ${roomsLoading ? 'animate-spin' : ''}`} />
              <span className="hidden sm:inline">刷新列表</span>
            </button>
          </div>

          {roomsLoading && rooms.length === 0 ? (
            <div data-guide="home-lobby">
              <MusicLoading label="正在寻找房间" inline />
            </div>
          ) : error && rooms.length === 0 ? (
            <div data-guide="home-lobby" className="flex flex-col items-center justify-center py-24 px-4 text-center bg-red-500/[0.04] border border-red-500/15 rounded-[32px]">
              <div className="w-24 h-24 rounded-full bg-red-500/10 flex items-center justify-center mb-6">
                <Activity className="w-10 h-10 text-red-400/80" />
              </div>
              <h3 className="om-product-home-section-title text-xl font-bold mb-3">房间加载失败</h3>
              <p className="om-product-home-section-body mb-8 max-w-sm">网络不稳定或服务暂时无响应。稍后重试即可，不影响你创建或加入房间。</p>
              <button
                type="button"
                onClick={() => void fetchRooms()}
                disabled={roomsLoading}
                className="flex items-center gap-2 px-8 py-4 rounded-full bg-white text-black font-bold hover:bg-white/90 hover:scale-105 transition-all disabled:opacity-50"
              >
                <RefreshCw className={`w-5 h-5 ${roomsLoading ? 'animate-spin' : ''}`} />
                重新加载
              </button>
            </div>
          ) : rooms.length === 0 ? (
            <div data-guide="home-lobby" className="flex flex-col items-center justify-center py-24 px-4 text-center om-product-home-surface border rounded-2xl">
              <div className="om-product-empty-icon">
                <Headphones className="w-7 h-7" aria-hidden="true" />
              </div>
              <h3 className="om-product-home-section-title text-xl font-bold mb-3">当前没有房间</h3>
              <p className="om-product-home-section-body mb-8 max-w-sm">一切都很安静。不如由你来开启第一首歌，邀请朋友们一起来听吧。</p>
              <button
                type="button"
                onClick={() => void openRoomDialog('create')}
                className="flex items-center gap-2 px-8 py-4 rounded-full bg-white text-black font-bold hover:bg-white/90 hover:scale-105 transition-all"
              >
                <Plus className="w-5 h-5" />
                创建我的房间
              </button>
            </div>
          ) : (
            <div className="space-y-10">
              {recentRooms.length > 0 && (
                <section>
                  <div className="flex items-center gap-2 mb-6">
                    <History className="w-5 h-5 text-sky-400" />
                    <h3 className="om-product-home-section-title text-lg font-bold">最近去过</h3>
                  </div>
                  {/* 这里改成了更宽的网格，最大 3 列，从而让卡片变宽 */}
                  <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-5 sm:gap-6">
                    {recentRooms.map((room, index) => (
                      <div key={room.id} className="home-room-grid-item">
                        <RoomCard
                          room={room}
                          onJoin={handleRoomCardClick}
                          guideAnchor={index === 0}
                        />
                      </div>
                    ))}
                  </div>
                </section>
              )}
              {otherRooms.length > 0 && (
                <section>
                  {recentRooms.length > 0 && (
                    <div className="flex items-center gap-2 mb-6 mt-4">
                      <Search className="w-5 h-5 text-white/50" />
                      <h3 className="om-product-home-section-title text-lg font-bold">探索更多</h3>
                    </div>
                  )}
                  {/* 同样最大 3 列，保证宽度充足 */}
                  <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-5 sm:gap-6">
                    {visibleOtherRooms.map((room, index) => (
                      <div key={room.id} className="home-room-grid-item">
                        <RoomCard
                          room={room}
                          onJoin={handleRoomCardClick}
                          guideAnchor={recentRooms.length === 0 && index === 0}
                        />
                      </div>
                    ))}
                  </div>
                  {visibleOtherRooms.length < otherRooms.length && (
                    <div className="mt-6 flex justify-center">
                      <button
                        type="button"
                        onClick={() => setRoomListLimit((limit) => Math.min(otherRooms.length, limit + HOME_ROOM_PAGE_SIZE))}
                        className="rounded-full border border-white/10 bg-white/[0.04] px-5 py-2.5 text-sm font-semibold text-white/65 transition-colors hover:border-white/20 hover:bg-white/[0.08] hover:text-white"
                      >
                        加载更多房间（已显示 {visibleOtherRooms.length}/{otherRooms.length}）
                      </button>
                    </div>
                  )}
                </section>
              )}
            </div>
          )}
          </div>
        )}
      </main>
      {!embedded && <PersonalPlayerDock player={player} onStart={findMusic} onExpand={() => setImmersive(true)} onQueue={() => setQueueOpen(true)} onPersonalFm={() => {
        if (accountId) setFmOpen(true);
        else window.dispatchEvent(new Event('openmusic:account-auth-required'));
      }} onPlaylistRoaming={() => selectView('playlists')}>
        <ListeningNavigation view={view} onSelect={selectView} mobile />
      </PersonalPlayerDock>}

      {categoryOpen && (
        <Modal title="整理收藏分类" onClose={() => { if (!categorySaving) setCategoryOpen(false); }}>
          <form className="grid gap-3" onSubmit={(event) => { event.preventDefault(); void saveCategory(); }}>
            <label className="grid gap-1 text-sm">收藏歌曲
              <select className="om-workspace-search" aria-label="收藏歌曲" value={categorySongKey} onChange={(event) => {
                const next = favorites.find((song) => songKey(song) === event.target.value);
                setCategorySongKey(event.target.value);
                setCategoryTarget(next?.category || '');
              }}>
                <option value="">只新建分类</option>
                {favorites.map((song) => <option key={songKey(song)} value={songKey(song)}>{song.name} · {song.artist}</option>)}
              </select>
            </label>
            <label className="grid gap-1 text-sm">移到已有分类
              <select className="om-workspace-search" aria-label="移到已有分类" value={categoryTarget} onChange={(event) => setCategoryTarget(event.target.value)} disabled={!categorySongKey || Boolean(newCategory.trim())}>
                <option value="">未分类</option>
                {categories.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            </label>
            <label className="grid gap-1 text-sm">或新建分类
              <input className="om-workspace-search" aria-label="新分类名称" maxLength={30} value={newCategory} onChange={(event) => setNewCategory(event.target.value)} />
            </label>
            {categoryError && <p className="text-sm text-[var(--product-accent)]" role="alert">{categoryError}</p>}
            <button type="submit" className="om-workspace-primary" disabled={categorySaving || (!categorySongKey && !newCategory.trim())}>保存分类</button>
          </form>
        </Modal>
      )}

      {inviteOpen && (
        <Modal title="邀请一起听" onClose={() => { if (!inviteStarting) setInviteOpen(false); }}>
          <p className="mb-3 text-sm text-[var(--product-muted)]">
            {player.current ? '好友加入后，会从这首歌的当前进度开始听。' : '好友加入后，可以一起点歌、播放和聊天。'}
          </p>
          {player.current && <div className="om-workspace-panel flex items-center justify-between gap-3">
            <div className="min-w-0"><strong className="block truncate">{player.current.name}</strong><span className="block truncate text-sm text-[var(--product-muted)]">{player.current.artist}</span></div>
            <time className="shrink-0 text-sm tabular-nums">{formatDuration(player.position)}</time>
          </div>}
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" className="om-workspace-primary" disabled={inviteStarting} onClick={() => { void startTogether(); }}>{inviteStarting ? '正在创建…' : '生成邀请链接'}</button>
            <button type="button" className="om-product-more" disabled={inviteStarting} onClick={() => { setInviteOpen(false); selectView('lobby'); }}>房间大厅</button>
          </div>
        </Modal>
      )}

      {fmOpen && (
        <Modal title="私人漫游" onClose={() => setFmOpen(false)}>
          <form className="grid gap-3" onSubmit={(event) => {
            event.preventDefault();
            setFmOpen(false);
            void player.loadRoaming({ source: fmSource, mode: fmMode });
          }}>
            <select className="om-workspace-search" aria-label="漫游音源" value={fmSource} onChange={(event) => { setFmSource(event.target.value as MusicSource); setFmMode(DEFAULT_FM_MODE); }}>
              {(['netease', 'tencent', 'kugou', 'qishui'] as const).map((source) => <option key={source} value={source}>{getFmSourceLabel(source)}</option>)}
            </select>
            <select className="om-workspace-search" aria-label="漫游模式" value={fmMode} onChange={(event) => setFmMode(event.target.value)}>
              {getFmModeOptions(fmSource).map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
            <button className="om-workspace-primary" type="submit">开始漫游</button>
          </form>
        </Modal>
      )}

      {queueOpen && (
        <Modal title="播放队列" onClose={() => setQueueOpen(false)}>
          {player.roaming && <button type="button" className="om-workspace-primary mb-3" onClick={() => { setQueueOpen(false); setFmOpen(true); }}>设置私人漫游</button>}
          {player.current && (
            <button type="button" className="om-workspace-primary mb-3" disabled={favoriteSaving} onClick={() => { void saveCurrentFavorite(); }}>
              {isFavorite(player.current) ? '取消收藏当前歌曲' : '收藏当前歌曲'}
            </button>
          )}
          <ListeningTrackRows songs={player.songs} empty="搜索或选择一首歌曲开始播放" onPlay={(song) => { void player.play(song); }} />
        </Modal>
      )}

      {immersive && player.current && (
        <div className="om-personal-immersive" role="dialog" aria-modal="true" aria-label="沉浸播放器" onKeyDown={(event) => { if (event.key === 'Escape') setImmersive(false); }}>
          <Suspense fallback={<MusicLoading label="正在加载沉浸播放" inline />}>
            <ListeningScene scene={scene === 'original' ? 'aurora' : scene} song={player.current} time={player.position} />
          </Suspense>
          <div className="om-personal-scene-header">
            <button type="button" autoFocus onClick={() => setImmersive(false)}>退出沉浸</button>
            <select aria-label="沉浸背景" value={scene === 'original' ? 'aurora' : scene} onChange={(event) => {
              const next = event.target.value as ImmersiveScene;
              setScene(next);
              writeImmersiveScene(next);
            }}>
              {IMMERSIVE_SCENES.filter((item) => item.id !== 'original').map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select>
          </div>
          <div className="om-personal-scene-controls">
            <button type="button" aria-label={player.playing ? '暂停播放' : '继续播放'} onClick={() => { void player.toggle(); }}>
              {player.playing ? <Pause size={18} aria-hidden="true" /> : <Play size={18} aria-hidden="true" />}
              <span>{player.playing ? '暂停' : '播放'}</span>
            </button>
            <input aria-label="沉浸播放进度" type="range" min="0" max={player.duration || 0} value={Math.min(player.position, player.duration)} step="0.1" disabled={!player.duration} onChange={(event) => player.seek(Number(event.target.value))} />
          </div>
        </div>
      )}

      {/* 弹窗: 创建房间 */}
      {showCreate && (
        <Modal title="创建新房间" onClose={() => { setShowCreate(false); setCreateRoomName(''); setCreatePassword(''); setModalError(''); }}>
          <form
            className="space-y-5"
            autoComplete="off"
            onSubmit={(e) => {
              e.preventDefault();
              if (!actionLoading) void handleCreate();
            }}
          >
            <div>
              <label className="block text-sm font-medium text-white/60 mb-2 pl-1">给房间起个名字</label>
              <input
                type="text"
                name="om-room-name"
                value={createRoomName}
                onChange={(e) => { setCreateRoomName(e.target.value); if (modalError) setModalError(''); }}
                placeholder="例如：周杰伦专场、深夜EMO"
                maxLength={20}
                className={inputCls}
                autoFocus
                autoComplete="off"
                data-1p-ignore
                data-lpignore="true"
                data-form-type="other"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-white/60 mb-2 pl-1">访问密码 <span className="text-white/30 font-normal">(可选，至少 4 位)</span></label>
              <input
                type="text"
                inputMode="text"
                name="om-room-gate"
                value={createPassword}
                onChange={(e) => { setCreatePassword(e.target.value); if (modalError) setModalError(''); }}
                placeholder="留空即为公开房间"
                maxLength={32}
                className={`${inputCls} om-secret-input`}
                autoComplete="off"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                data-1p-ignore
                data-lpignore="true"
                data-bwignore="true"
                data-form-type="other"
              />
            </div>
            {modalError && (
              <div className="flex items-center gap-2 px-4 py-3 rounded-2xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                <Activity className="w-4 h-4 flex-shrink-0" />
                {modalError}
              </div>
            )}
            <button
              type="submit"
              disabled={actionLoading}
              className="w-full flex items-center justify-center gap-2 bg-white text-black hover:bg-gray-200 disabled:opacity-50 font-bold py-4 rounded-2xl transition-all mt-2"
            >
              {actionLoading ? <Loader2 className="w-5 h-5 animate-spin" /> : <Sparkles className="w-5 h-5" />}
              开启音乐之旅
            </button>
          </form>
        </Modal>
      )}

      {/* 弹窗: 加入房间 */}
      {showJoin && (
        <Modal title="加入房间" onClose={() => { setShowJoin(false); setJoinCode(''); setJoinPassword(''); setModalError(''); }}>
          <form
            className="space-y-5"
            autoComplete="off"
            onSubmit={(e) => {
              e.preventDefault();
              if (!actionLoading) void handleJoinByCode();
            }}
          >
            <div>
              <label className="block text-sm font-medium text-white/60 mb-2 pl-1">房间代码</label>
              <input
                type="text"
                name="om-room-code"
                value={joinCode}
                onChange={(e) => { setJoinCode(e.target.value.toUpperCase()); if (modalError) setModalError(''); }}
                placeholder="输入 6 位房间号"
                maxLength={6}
                className={`${inputCls} uppercase tracking-[0.2em] font-mono text-center text-lg`}
                autoFocus
                autoComplete="off"
                data-1p-ignore
                data-lpignore="true"
                data-form-type="other"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-white/60 mb-2 pl-1">房间密码 <span className="text-white/30 font-normal">(如未上锁请留空)</span></label>
              <input
                type="text"
                inputMode="text"
                name="om-room-gate-join"
                value={joinPassword}
                onChange={(e) => { setJoinPassword(e.target.value); if (modalError) setModalError(''); }}
                placeholder="输入密码"
                maxLength={32}
                className={`${inputCls} om-secret-input`}
                autoComplete="off"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                data-1p-ignore
                data-lpignore="true"
                data-bwignore="true"
                data-form-type="other"
              />
            </div>
            {modalError && (
              <div className="flex items-center gap-2 px-4 py-3 rounded-2xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                <Activity className="w-4 h-4 flex-shrink-0" />
                {modalError}
              </div>
            )}
            <button
              type="submit"
              disabled={actionLoading}
              className="w-full flex items-center justify-center gap-2 bg-white/10 hover:bg-white/20 border border-white/10 disabled:opacity-50 text-white font-bold py-4 rounded-2xl transition-all mt-2"
            >
              {actionLoading ? <Loader2 className="w-5 h-5 animate-spin" /> : <ArrowRight className="w-5 h-5" />}
              立即加入
            </button>
          </form>
        </Modal>
      )}

      {downloadModalOpen && (
        <Suspense fallback={null}>
          <ClientDownloadModal open onClose={() => setDownloadModalOpen(false)} />
        </Suspense>
      )}
      {contributionOpen && (
        <Suspense fallback={null}>
          <MusicContributionModal open onClose={() => setContributionOpen(false)} defaultProvider={nickname} enabledPlatforms={contributionPlatforms} />
        </Suspense>
      )}

      {siteAnnouncementOpen && (
        <Suspense fallback={null}>
          <SiteAnnouncementPopup
            open
            title={siteAnnouncement?.title}
            text={siteAnnouncement?.text || ''}
            onClose={handleCloseSiteAnnouncement}
          />
        </Suspense>
      )}

      {toast && (
        <Toast
          message={toast.message}
          type={toast.type}
          onClose={() => setToast(null)}
        />
      )}

      {!embedded && <Suspense fallback={null}>
        <UserGuideTour scope="home" paused={siteAnnouncementOpen || accountPanelOpen || contributionOpen || showCreate || showJoin || inviteOpen || immersive || queueOpen || categoryOpen} delayMs={1000} />
      </Suspense>}
    </div>
  );
}
