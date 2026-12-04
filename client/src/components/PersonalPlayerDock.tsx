import type { ReactNode } from 'react';
import { Disc3, ListOrdered, Loader2, Pause, Play, SkipBack, SkipForward } from 'lucide-react';
import { formatDuration } from '../api/music';
import type { PersonalPlayMode, usePersonalPlayback } from '../hooks/usePersonalPlayback';
import { PLAY_MODE_META, PLAY_MODE_ORDER } from '../lib/playMode';
import SongCover from './SongCover';

export default function PersonalPlayerDock({ player, onStart, onExpand, onQueue, onPersonalFm, onPlaylistRoaming, children }: {
  player: ReturnType<typeof usePersonalPlayback>;
  onStart: () => void;
  onExpand: () => void;
  onQueue: () => void;
  onPersonalFm: () => void;
  onPlaylistRoaming: () => void;
  children: ReactNode;
}) {
  const { current, playing, loading, position, duration, mode, setMode, toggle, move, seek } = player;
  const ModeIcon = PLAY_MODE_META[mode].Icon;
  return (
    <footer className="om-workspace-dock om-personal-dock" aria-label="播放器" data-guide="home-listening">
      <button className="om-dock-track text-left" type="button" onClick={current ? onExpand : onStart} aria-label={current ? '打开沉浸播放' : '查找歌曲'}>
        {current ? <SongCover song={current} size="tiny" className="om-personal-dock-cover" /> : <span><Disc3 size={22} aria-hidden="true" /></span>}
        <span><strong>{current?.name || '暂无播放'}</strong><small>{current?.artist || '自己听'}</small></span>
      </button>
      <div className="om-dock-controls">
        <button type="button" disabled={!current} aria-label="上一首" onClick={() => move(-1)}><SkipBack size={16} aria-hidden="true" /><span>上一首</span></button>
        <button type="button" className="om-dock-play" aria-label={current ? playing ? '暂停播放' : '继续播放' : '查找歌曲并播放'} disabled={loading} onClick={current ? () => { void toggle(); } : onStart}>
          {loading ? <Loader2 size={17} className="animate-spin" aria-hidden="true" /> : playing ? <Pause size={17} aria-hidden="true" /> : <Play size={17} aria-hidden="true" />}
          <span>{loading ? '加载中' : current ? playing ? '暂停' : '播放' : '找歌'}</span>
        </button>
        <button type="button" disabled={!current} aria-label="下一首" onClick={() => move(1)}><span>下一首</span><SkipForward size={16} aria-hidden="true" /></button>
      </div>
      <div className="om-personal-dock-tools">
        <label className="om-personal-mode-toggle">
          <ModeIcon size={15} aria-hidden="true" />
          <span>播放方式</span>
          <select aria-label="播放方式" value={player.roaming ? 'personal-fm' : mode} onChange={(event) => {
            const next = event.target.value;
            if (next === 'personal-fm') onPersonalFm();
            else if (next === 'playlist-roaming') onPlaylistRoaming();
            else { player.stopRoaming(); setMode(next as PersonalPlayMode); }
          }}>
            {PLAY_MODE_ORDER.filter((option) => option !== 'user-round-robin').map((option) => <option key={option} value={option}>{PLAY_MODE_META[option].label}</option>)}
            <option value="personal-fm">私人漫游</option>
            <option value="playlist-roaming">歌单漫游</option>
          </select>
        </label>
        <button type="button" className="om-dock-queue" onClick={onQueue} aria-label="打开播放队列"><ListOrdered size={17} aria-hidden="true" /><span>队列</span></button>
      </div>
      {current && <div className="om-personal-progress">
        <span>{formatDuration(position)}</span>
        <input aria-label="播放进度" type="range" min="0" max={duration || 0} value={Math.min(position, duration)} step="0.1" disabled={!duration} onChange={(event) => seek(Number(event.target.value))} />
        <span>{formatDuration(duration)}</span>
      </div>}
      {player.error && <p className="om-personal-playback-error" role="status">{player.error}</p>}
      {children}
    </footer>
  );
}
