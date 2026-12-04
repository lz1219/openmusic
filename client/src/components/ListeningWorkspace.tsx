import type { ReactNode } from 'react';
import {
  ArrowRight, AudioLines, Clock3, Headphones, Heart, House, ListMusic,
  MessagesSquare, Pause, Play, Sparkles, UsersRound,
} from 'lucide-react';
import { formatDuration, songKey } from '../api/music';
import type { Song } from '../types';
import SongCover from './SongCover';

export type ListeningView = 'home' | 'discover' | 'together' | 'lobby' | 'favorite' | 'playlists' | 'recent' | 'search';

const navigation = [
  { id: 'home', label: '听歌', icon: House },
  { id: 'discover', label: '发现', icon: Sparkles },
  { id: 'together', label: '一起听', icon: UsersRound },
  { id: 'lobby', label: '房间大厅', icon: MessagesSquare },
  { id: 'favorite', label: '我的收藏', icon: Heart },
  { id: 'playlists', label: '我的歌单', icon: ListMusic },
  { id: 'recent', label: '播放历史', icon: Clock3 },
] as const;

export function ListeningNavigation({ view, onSelect, mobile = false }: {
  view: ListeningView;
  onSelect: (view: ListeningView) => void;
  mobile?: boolean;
}) {
  const items = mobile ? navigation.filter(({ id }) => ['home', 'discover', 'together', 'favorite'].includes(id)) : navigation;
  return (
    <nav className={mobile ? 'om-workspace-mobile-nav' : 'om-workspace-nav'} aria-label={mobile ? '手机主导航' : '主导航'}>
      {items.map(({ id, label, icon: Icon }) => (
        <div key={id}>
          {!mobile && id === 'favorite' && <p>我的音乐</p>}
          <button type="button" aria-current={view === id || (mobile && id === 'favorite' && (view === 'playlists' || view === 'recent')) || (mobile && id === 'together' && view === 'lobby') ? 'page' : undefined} onClick={() => onSelect(id)}>
            <Icon size={17} aria-hidden="true" />
            {mobile && id === 'favorite' ? '音乐库' : label}
          </button>
        </div>
      ))}
    </nav>
  );
}

export function ListeningTrackRows({ songs, empty, onPlay }: {
  songs: Song[];
  empty: string;
  onPlay?: (song: Song) => void;
}) {
  if (!songs.length) return <p className="om-workspace-placeholder">{empty}</p>;
  return (
    <ul className="om-workspace-tracks">
      {songs.map((song, index) => (
        <li key={`${songKey(song)}:${index}`}>
          {onPlay ? (
            <button type="button" className="om-workspace-track" onClick={() => onPlay(song)} aria-label={`播放 ${song.name}`}>
              <TrackDescription song={song} />
            </button>
          ) : (
            <div className="om-workspace-track"><TrackDescription song={song} /></div>
          )}
        </li>
      ))}
    </ul>
  );
}

function TrackDescription({ song }: { song: Song }) {
  return <>
    <SongCover song={song} className="om-workspace-track-cover" />
    <span className="om-workspace-track-title"><strong>{song.name}</strong><small>{song.artist}</small></span>
    {song.duration ? <small className="om-workspace-track-time">{formatDuration(song.duration / 1000)}</small> : null}
  </>;
}

export function TogetherActions({ onQuick, onLobby, lobbyTitle = '完整房间' }: { onQuick: () => void; onLobby: () => void; lobbyTitle?: string }) {
  return (
    <section className="om-workspace-panel">
      <h2>一起听</h2>
      <button type="button" className="om-workspace-action" onClick={onQuick}>
        <Headphones size={18} aria-hidden="true" />
        <span><strong>快速共听</strong><small>通过邀请链接加入，同步播放</small></span>
        <ArrowRight size={15} aria-hidden="true" />
      </button>
      <button type="button" className="om-workspace-action" onClick={onLobby}>
        <MessagesSquare size={18} aria-hidden="true" />
        <span><strong>{lobbyTitle}</strong><small>聊天、点歌、队列和房间管理</small></span>
        <ArrowRight size={15} aria-hidden="true" />
      </button>
    </section>
  );
}

export function ListeningOverview({ current, playing = false, queue, favorites, recent, onStart, onToggle,
  onPlay, onFavorites, onRecent, onQuick, onLobby, action, discovery, lobbyTitle, status = '自己听' }: {
  current?: Song | null;
  playing?: boolean;
  queue: Song[];
  favorites: Song[];
  recent: Song[];
  onStart: () => void;
  onToggle?: () => void;
  onPlay: (song: Song) => void;
  onFavorites: () => void;
  onRecent: () => void;
  onQuick: () => void;
  onLobby: () => void;
  action?: ReactNode;
  discovery?: ReactNode;
  lobbyTitle?: string;
  status?: string;
}) {
  return (
    <>
      <div className="om-workspace-heading"><h1>听歌</h1><span className="om-workspace-status">{status}</span></div>
      <div className="om-workspace-overview-grid">
        <div className="om-workspace-stack">
          <section className="om-workspace-now" data-idle={!current || undefined}>
            <div>
              {current && <p className="om-workspace-now-label"><AudioLines size={15} aria-hidden="true" /> 正在播放</p>}
              <h2>{current?.name || '从一首歌开始'}</h2>
              {current && <p>{[current.artist, current.album].filter(Boolean).join(' · ')}</p>}
              <div className="om-workspace-now-actions">
                <button className="om-workspace-primary" type="button" onClick={current ? onToggle : onStart} disabled={Boolean(current && !onToggle)}>
                  {playing ? <Pause size={15} aria-hidden="true" /> : <Play size={15} aria-hidden="true" />}
                  {current ? playing ? '暂停播放' : '继续播放' : '搜索歌曲'}
                </button>
                {action}
              </div>
            </div>
            {current && <div className="om-workspace-now-art"><SongCover song={current} size="medium" className="om-workspace-cover" /></div>}
          </section>
          {favorites.length > 0 && <section>
            <div className="om-workspace-panel-heading"><h2>我的收藏</h2><button type="button" onClick={onFavorites}>查看分类 <ArrowRight size={15} aria-hidden="true" /></button></div>
            <ListeningTrackRows songs={favorites.slice(0, 3)} empty="还没有可显示的收藏" onPlay={onPlay} />
          </section>}
        </div>
        <div className="om-workspace-stack om-workspace-sidebar">
          <section className="om-workspace-panel">
            <div className="om-workspace-panel-heading"><h2>接下来播放</h2>{queue.length > 0 && <small>{queue.length} 首</small>}</div>
            <ListeningTrackRows songs={queue.slice(0, 5)} empty="播放队列为空" />
          </section>
          <TogetherActions onQuick={onQuick} onLobby={onLobby} lobbyTitle={lobbyTitle} />
        </div>
      </div>
      {discovery}
      <section className="om-workspace-recent">
        <div className="om-workspace-panel-heading"><h2>最近播放</h2><button type="button" onClick={onRecent}>查看全部 <ArrowRight size={15} aria-hidden="true" /></button></div>
        {recent.length ? (
          <div className="om-workspace-recent-grid">
            {recent.slice(0, 3).map((song) => (
              <button key={songKey(song)} type="button" onClick={() => onPlay(song)}>
                <SongCover song={song} size="medium" className="om-workspace-cover" />
                <strong>{song.name}</strong><small>{song.artist}</small>
              </button>
            ))}
          </div>
        ) : <p className="om-workspace-placeholder">还没有播放记录</p>}
      </section>
    </>
  );
}
