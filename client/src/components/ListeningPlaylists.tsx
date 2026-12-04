import { lazy, Suspense, useState } from 'react';
import { Import, ListMusic, Plus, Trash2 } from 'lucide-react';
import { songKey } from '../api/music';
import { importPlaylist, type PlaylistPlatform } from '../api/music/playlist';
import type { Song } from '../types';
import { ListeningTrackRows } from './ListeningWorkspace';

const PlaylistImportModal = lazy(() => import('./PlaylistImportModal'));
type Playlist = { id: string; name: string; songs: Song[] };

function loadPlaylists(storageKey: string): Playlist[] {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(storageKey) || '[]');
    if (Array.isArray(raw)) return raw.filter((item): item is Playlist => Boolean(item?.id && item?.name && Array.isArray(item?.songs)));
  } catch { /* 浏览器存储不可用时显示空列表 */ }
  return [];
}

export default function ListeningPlaylists({ accountId, favorites, onLogin, onPlay, onPlayAll, onRoam, showHeading = true }: {
  accountId: string | null;
  favorites: Song[];
  onLogin: () => void;
  onPlay: (song: Song) => void;
  onPlayAll: (songs: Song[]) => void;
  onRoam?: (songs: Song[]) => void;
  showHeading?: boolean;
}) {
  const storageKey = `openmusic:my-playlists:v1:${accountId}`;
  const [items, setItems] = useState(() => accountId ? loadPlaylists(storageKey) : []);
  const [selected, setSelected] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [creating, setCreating] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState('');
  const playlist = items.find((item) => item.id === selected);

  const update = (change: (current: Playlist[]) => Playlist[]) => {
    if (!accountId) return false;
    try {
      const next = change(loadPlaylists(storageKey));
      localStorage.setItem(storageKey, JSON.stringify(next));
      setError('');
      setItems(next);
      return true;
    } catch {
      setError('无法保存歌单，请检查浏览器存储空间');
      return false;
    }
  };

  const save = (title: string, songs: Song[]) => {
    const clean = title.trim().slice(0, 60);
    if (!clean) return false;
    const next = {
      id: crypto.randomUUID(), name: clean,
      songs: songs.slice(0, 200).map(({ id, source, name: songName, artist, album, pic, duration }) => ({ id, source, name: songName, artist, album, pic, duration })),
    };
    if (!update((current) => [next, ...current])) return false;
    setSelected(next.id);
    return true;
  };

  const importFromPlatform = async (platform: PlaylistPlatform, input: string) => {
    if (importing) return;
    setImporting(true);
    try {
      const result = await importPlaylist(platform, input);
      if (!result.songs.length) { setError('这个歌单暂时没有可用歌曲'); return; }
      if (save(result.name, result.songs)) setImportOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '导入失败，请重试');
    } finally {
      setImporting(false);
    }
  };

  if (!accountId) return (
    <>
      {showHeading && <div className="om-workspace-heading"><h1>我的歌单</h1></div>}
      <section className="om-workspace-panel">
        <p className="om-workspace-placeholder">登录后可以新建和导入歌单</p>
        <button type="button" className="om-workspace-primary" onClick={onLogin}>登录 / 注册</button>
      </section>
    </>
  );

  return (
    <>
      <div className={showHeading ? 'om-workspace-heading' : 'mb-3'}>
        {showHeading && <h1>我的歌单</h1>}
        <div className="flex flex-wrap gap-2">
          <button className="om-workspace-primary" type="button" onClick={() => setCreating((value) => !value)}><Plus size={16} aria-hidden="true" /> 新建歌单</button>
          <button className="om-product-more" type="button" onClick={() => setImportOpen(true)}><Import size={16} aria-hidden="true" /> 导入歌单</button>
        </div>
      </div>
      {creating && (
        <form className="om-workspace-panel mb-3 flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (save(name, [])) { setName(''); setCreating(false); }
        }}>
          <input className="om-workspace-search rounded-lg" autoFocus maxLength={60} required value={name} onChange={(event) => setName(event.target.value)} aria-label="歌单名称" placeholder="输入歌单名称" />
          <button className="om-workspace-primary" type="submit">保存</button>
        </form>
      )}
      {error && <p className="om-workspace-placeholder" role="alert">{error}</p>}
      {playlist ? (
        <section className="om-workspace-panel">
          <div className="om-workspace-panel-heading"><h2>{playlist.name}</h2><button type="button" onClick={() => setSelected(null)}>返回歌单</button></div>
          <div className="flex flex-wrap items-center gap-2 py-2">
            <button className="om-workspace-primary" type="button" disabled={!playlist.songs.length} onClick={() => onPlayAll(playlist.songs)}>播放全部</button>
            {onRoam && <button className="om-workspace-primary" type="button" disabled={!playlist.songs.length} onClick={() => onRoam(playlist.songs)}>歌单漫游</button>}
            <label className="min-w-0">
              <span className="sr-only">从收藏添加歌曲</span>
              <select
                value=""
                className="om-workspace-search rounded-lg"
                onChange={(event) => {
                  const track = favorites.find((song) => songKey(song) === event.target.value);
                  if (!track) return;
                  const { id, source, name: songName, artist, album, pic, duration } = track;
                  update((current) => current.map((item) => item.id === playlist.id && !item.songs.some((song) => songKey(song) === songKey(track))
                    ? { ...item, songs: [...item.songs, { id, source, name: songName, artist, album, pic, duration }] }
                    : item));
                }}
              >
                <option value="">从收藏添加歌曲</option>
                {favorites.filter((song) => !playlist.songs.some((item) => songKey(item) === songKey(song))).map((song) => <option key={songKey(song)} value={songKey(song)}>{song.name} · {song.artist}</option>)}
              </select>
            </label>
            <button type="button" className="om-workspace-primary" onClick={() => {
              if (window.confirm(`删除「${playlist.name}」？`) && update((current) => current.filter((item) => item.id !== playlist.id))) setSelected(null);
            }}><Trash2 size={15} aria-hidden="true" /> 删除歌单</button>
          </div>
          <ListeningTrackRows songs={playlist.songs} empty="歌单为空，可从收藏添加歌曲" onPlay={onPlay} />
        </section>
      ) : (
        <section className="om-workspace-panel">
          <h2>歌单目录</h2>
          {items.length ? items.map((item) => (
            <button key={item.id} className="om-workspace-action" type="button" onClick={() => setSelected(item.id)}>
              <ListMusic size={18} aria-hidden="true" /><span><strong>{item.name}</strong><small>{item.songs.length} 首</small></span>
            </button>
          )) : <p className="om-workspace-placeholder">还没有歌单</p>}
        </section>
      )}
      {importOpen && (
        <Suspense fallback={null}>
          <PlaylistImportModal open loading={importing} onClose={() => setImportOpen(false)} onImport={(platform, input) => { void importFromPlatform(platform, input); }} />
        </Suspense>
      )}
    </>
  );
}
