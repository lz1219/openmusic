import { useEffect, useState } from 'react';
import { ArrowDownOutlined, ArrowUpOutlined, CloseOutlined } from '@ant-design/icons';
import { Alert, App as AntApp, Button, Input, Select, Spin } from 'antd';
import type { Song } from '../../types';
import LoginForm from './LoginForm';
import { adminFetch } from './utils';
import './stationWorkspace.css';

const ENDPOINT = '/api/admin/station-selection';
type StationSong = Pick<Song, 'source' | 'id' | 'name' | 'artist'> & {
  album: string;
  pic: string;
  duration: number | null;
};
type Selection = { revision: number; songs: StationSong[] };
const SOURCES: Record<Song['source'], string> = {
  netease: '网易云音乐',
  tencent: 'QQ 音乐',
  kugou: '酷狗音乐',
  qishui: '汽水音乐',
};
const EMPTY = { source: 'netease' as const, id: '', name: '', artist: '' };

function errorInfo(reason: unknown) {
  return {
    message: reason instanceof Error ? reason.message : '操作失败，请重试',
    status: reason && typeof reason === 'object' && 'status' in reason ? reason.status : 0,
  };
}

function Workspace() {
  const [loggedIn, setLoggedIn] = useState<boolean | null>(null);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [revisionLoad, setRevisionLoad] = useState(0);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [entry, setEntry] = useState<Pick<StationSong, 'source' | 'id' | 'name' | 'artist'>>(EMPTY);
  const [notice, setNotice] = useState<{ type: 'error' | 'success'; message: string } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void adminFetch('/api/admin/session', { signal: controller.signal })
      .then(() => { if (!controller.signal.aborted) setLoggedIn(true); })
      .catch(reason => {
        if (controller.signal.aborted) return;
        if (errorInfo(reason).status !== 401) setNotice({ type: 'error', message: errorInfo(reason).message });
        setLoggedIn(false);
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!loggedIn) return;
    const controller = new AbortController();
    setLoading(true);
    void adminFetch<Selection>(ENDPOINT, { signal: controller.signal })
      .then(result => {
        if (controller.signal.aborted) return;
        setSelection(result);
        setDirty(false);
        setNotice(null);
      })
      .catch(reason => {
        if (controller.signal.aborted) return;
        const error = errorInfo(reason);
        setNotice({ type: 'error', message: error.message });
        if (error.status === 401) setLoggedIn(false);
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [loggedIn, revisionLoad]);

  function edit(songs: StationSong[]) {
    setSelection(current => current && { ...current, songs });
    setDirty(true);
    setNotice(null);
  }

  function move(from: number, to: number) {
    if (!selection) return;
    const songs = [...selection.songs];
    const [song] = songs.splice(from, 1);
    songs.splice(to, 0, song);
    edit(songs);
  }

  async function save() {
    if (!selection || busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const saved = await adminFetch<Selection>(ENDPOINT, { method: 'PUT', body: JSON.stringify(selection) });
      setSelection(saved);
      setDirty(false);
      setNotice({ type: 'success', message: '首页选曲已保存' });
    } catch (reason) {
      const error = errorInfo(reason);
      setNotice({ type: 'error', message: error.message });
      if (error.status === 401) setLoggedIn(false);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    setBusy(true);
    try {
      await adminFetch('/api/admin/logout', { method: 'POST' });
      setSelection(null);
      setDirty(false);
      setLoggedIn(false);
      setNotice(null);
    } catch (reason) {
      setNotice({ type: 'error', message: errorInfo(reason).message });
    } finally {
      setBusy(false);
    }
  }

  if (loggedIn === null) return <div className="wanwan-station-loading"><Spin aria-label="正在检查后台会话" /></div>;
  if (!loggedIn) return <>
    {notice?.type === 'error' && <Alert type="error" message={notice.message} />}
    <LoginForm onLoggedIn={() => { setNotice(null); setLoggedIn(true); }} />
  </>;

  const locked = loading || busy;
  return <main className="wanwan-station-admin">
    <header className="wanwan-station-toolbar">
      <div>
        <p>万万管理</p>
        <h1>站长选曲</h1>
      </div>
      <Button disabled={locked} onClick={() => void logout()}>退出后台</Button>
    </header>
    <div className="wanwan-station-actions">
      <p>首曲展示在首页封套上，其余曲目按顺序展示。</p>
      <div>
        <Button disabled={locked} onClick={() => {
          if (!dirty || window.confirm('放弃当前编辑并读取服务器版本？')) setRevisionLoad(value => value + 1);
        }}>读取服务器版本</Button>
        <Button type="primary" disabled={!dirty || locked} loading={busy} onClick={() => void save()}>保存选曲</Button>
      </div>
    </div>
    {notice && <Alert showIcon type={notice.type} message={notice.message} />}
    {loading && !selection && <div className="wanwan-station-loading"><Spin aria-label="正在读取选曲" /></div>}
    {selection && <>
      <ol className="wanwan-station-tracks" aria-label="首页选曲顺序">
        {selection.songs.map((song, index) => <li key={`${song.source}:${song.id}`}>
          <div className="wanwan-station-cover">
            {song.pic && <img src={song.pic} referrerPolicy="no-referrer" alt="" />}
          </div>
          <div className="wanwan-station-song">
            <strong>{song.name}</strong>
            <small>{[song.artist, SOURCES[song.source], index === 0 && '首页封套'].filter(Boolean).join(' · ')}</small>
          </div>
          <div className="wanwan-station-order">
            {index > 0 && <Button size="small" disabled={locked} onClick={() => move(index, 0)}>设为首曲</Button>}
            <Button size="small" aria-label={`上移 ${song.name}`} icon={<ArrowUpOutlined />} disabled={locked || index === 0} onClick={() => move(index, index - 1)} />
            <Button size="small" aria-label={`下移 ${song.name}`} icon={<ArrowDownOutlined />} disabled={locked || index === selection.songs.length - 1} onClick={() => move(index, index + 1)} />
            <Button size="small" aria-label={`移除 ${song.name}`} icon={<CloseOutlined />} disabled={locked || selection.songs.length < 2} onClick={() => edit(selection.songs.filter((_, position) => position !== index))} />
          </div>
        </li>)}
      </ol>
      <form className="wanwan-station-add" onSubmit={event => {
        event.preventDefault();
        if (locked || selection.songs.length >= 12) return;
        const track = { ...entry, id: entry.id.trim(), name: entry.name.trim(), artist: entry.artist.trim(), album: '', pic: '', duration: null };
        if (!track.name || !/^[A-Za-z0-9_-]{1,200}$/.test(track.id)) return;
        if (selection.songs.some(song => song.source === track.source && song.id === track.id)) {
          setNotice({ type: 'error', message: '这首歌已在选曲中' });
          return;
        }
        edit([...selection.songs, track]);
        setEntry({ ...EMPTY, source: entry.source });
      }}>
        <Select aria-label="音源" disabled={locked} value={entry.source} onChange={source => setEntry({ ...entry, source })} options={Object.entries(SOURCES).map(([value, label]) => ({ value, label }))} />
        <Input aria-label="歌曲 ID" placeholder="歌曲 ID" maxLength={200} required disabled={locked} value={entry.id} onChange={event => setEntry({ ...entry, id: event.target.value })} />
        <Input aria-label="歌名" placeholder="歌名" maxLength={160} required disabled={locked} value={entry.name} onChange={event => setEntry({ ...entry, name: event.target.value })} />
        <Input aria-label="歌手" placeholder="歌手" maxLength={160} disabled={locked} value={entry.artist} onChange={event => setEntry({ ...entry, artist: event.target.value })} />
        <Button htmlType="submit" disabled={locked || selection.songs.length >= 12}>添加歌曲</Button>
      </form>
    </>}
  </main>;
}

export default function StationWorkspace() {
  return <AntApp className="wanwan-station-frame"><Workspace /></AntApp>;
}
