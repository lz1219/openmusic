import { lazy, Suspense, useState } from 'react';
import { Import, ListMusic, Plus, Trash2 } from 'lucide-react';
import { songKey } from '../api/music';
import { useAccountPlaylists } from '../hooks/useAccountPlaylists';
import { importPlaylist, type PlaylistPlatform } from '../api/music/playlist';
import type { Song } from '../types';
import { ListeningTrackRows } from './ListeningWorkspace';

const PlaylistImportModal = lazy(() => import('./PlaylistImportModal'));
export default function ListeningPlaylists({ accountId, favorites, onLogin, onPlay, onPlayAll, onRoam, showHeading = true }: {
  accountId: string | null;
  favorites: Song[];
  onLogin: () => void;
  onPlay: (song: Song) => void;
  onPlayAll: (songs: Song[]) => void;
  onRoam?: (songs: Song[]) => void;
  showHeading?: boolean;
}) {
  const { items, playlist, error, setError, pending, available, retry, open, close, save, append, remove } = useAccountPlaylists(accountId);
  const [name, setName] = useState('');
  const [creating, setCreating] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);

  const importFromPlatform = async (platform: PlaylistPlatform, input: string) => {
    if (importing) return;
    setImporting(true);
    try {
      const result = await importPlaylist(platform, input);
      if (!result.songs.length) { setError('这个歌单暂时没有可用歌曲'); return; }
      if (await save(result.name, result.songs)) setImportOpen(false);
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
          <button className="om-workspace-primary" type="button" disabled={!available || pending} onClick={() => setCreating((value) => !value)}><Plus size={16} aria-hidden="true" /> 新建歌单</button>
          <button className="om-product-more" type="button" disabled={!available || pending} onClick={() => setImportOpen(true)}><Import size={16} aria-hidden="true" /> 导入歌单</button>
        </div>
      </div>
      {creating && (
        <form className="om-workspace-panel mb-3 flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          void save(name, []).then(saved => { if (saved) { setName(''); setCreating(false); } });
        }}>
          <input className="om-workspace-search rounded-lg" autoFocus maxLength={60} required value={name} onChange={(event) => setName(event.target.value)} aria-label="歌单名称" placeholder="输入歌单名称" />
          <button className="om-workspace-primary" type="submit" disabled={!available || pending}>保存</button>
        </form>
      )}
      {error && <p className="om-workspace-placeholder" role="alert">{error} <button type="button" disabled={pending} onClick={retry}>重试</button></p>}
      {pending && !available && <p role="status">正在加载歌单</p>}
      {playlist ? (
        <section className="om-workspace-panel">
          <div className="om-workspace-panel-heading"><h2>{playlist.name}</h2><button type="button" onClick={close}>返回歌单</button></div>
          <div className="flex flex-wrap items-center gap-2 py-2">
            <button className="om-workspace-primary" type="button" disabled={!playlist.songs.length} onClick={() => onPlayAll(playlist.songs)}>播放全部</button>
            {onRoam && <button className="om-workspace-primary" type="button" disabled={!playlist.songs.length} onClick={() => onRoam(playlist.songs)}>歌单漫游</button>}
            <label className="min-w-0">
              <span className="sr-only">从收藏添加歌曲</span>
              <select
                value=""
                disabled={pending}
                className="om-workspace-search rounded-lg"
                onChange={(event) => {
                  const track = favorites.find((song) => songKey(song) === event.target.value);
                  if (!track) return;
                  void append(playlist.id, track);
                }}
              >
                <option value="">从收藏添加歌曲</option>
                {favorites.filter((song) => !playlist.songs.some((item) => songKey(item) === songKey(song))).map((song) => <option key={songKey(song)} value={songKey(song)}>{song.name} · {song.artist}</option>)}
              </select>
            </label>
            <button type="button" className="om-workspace-primary" onClick={() => {
              if (!pending && window.confirm(`删除「${playlist.name}」？`)) void remove(playlist.id);
            }}><Trash2 size={15} aria-hidden="true" /> 删除歌单</button>
          </div>
          <ListeningTrackRows songs={playlist.songs} empty="歌单为空，可从收藏添加歌曲" onPlay={onPlay} />
        </section>
      ) : (
        <section className="om-workspace-panel">
          <h2>歌单目录</h2>
          {items.length ? items.map((item) => (
            <button key={item.id} className="om-workspace-action" type="button" disabled={pending} onClick={() => void open(item.id)}>
              <ListMusic size={18} aria-hidden="true" /><span><strong>{item.name}</strong><small>{item.count} 首</small></span>
            </button>
          )) : available && !pending && <p className="om-workspace-placeholder">还没有歌单</p>}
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
