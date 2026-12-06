import { useEffect, useRef, useState } from 'react';
import { AccountPlaylistError, accountPlaylists, playlistSong } from '../api/accountPlaylists';
import type { AccountPlaylist, PlaylistDraft, PlaylistSummary } from '../api/accountPlaylists';
import { songKey } from '../api/music';
import type { Song } from '../types';

function readLocal(key: string): unknown[] {
  const records: unknown = JSON.parse(localStorage.getItem(key) ?? '[]');
  if (!Array.isArray(records)) throw new Error('本机歌单格式无效');
  return records;
}

function isDraft(value: unknown): value is PlaylistDraft {
  if (!value || typeof value !== 'object') return false;
  const item = value as Partial<PlaylistDraft>;
  return typeof item.id === 'string' && typeof item.name === 'string' && Array.isArray(item.songs);
}

function localDetail(draft: PlaylistDraft): AccountPlaylist {
  return { ...draft, count: draft.songs.length, cover: draft.songs[0]?.pic ?? '', updatedAt: 0 };
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : '歌单操作失败，请重试';
}

export function useAccountPlaylists(accountId: string | null) {
  const storageKey = `openmusic:my-playlists:v1:${accountId}`;
  const [items, setItems] = useState<PlaylistSummary[]>([]);
  const [playlist, setPlaylist] = useState<AccountPlaylist | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [available, setAvailable] = useState(false);
  const [reload, setReload] = useState(0);
  const session = useRef<{ controller: AbortController; mode: 'server' | 'local' | null } | null>(null);
  const working = useRef<AbortSignal | null>(null);
  const unconfirmed = useRef<{ owner: string; fingerprint: string; id: string } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const scope = { controller, mode: null } as NonNullable<typeof session.current>;
    session.current = scope;
    setItems([]);
    setPlaylist(null);
    setAvailable(false);
    setError('');
    if (!accountId) {
      setPending(false);
      return () => controller.abort();
    }
    const signal = controller.signal;
    setPending(true);
    void (async () => {
      let serverItems: PlaylistSummary[];
      try {
        serverItems = await accountPlaylists.list(signal);
      } catch (reason) {
        signal.throwIfAborted();
        if (!(reason instanceof AccountPlaylistError) || reason.status !== 404) throw reason;
        const local = readLocal(storageKey);
        setItems(local.filter(isDraft).map(localDetail));
        scope.mode = 'local';
        setAvailable(true);
        return;
      }
      scope.mode = 'server';
      setItems(serverItems);
      setAvailable(true);
      const original = readLocal(storageKey);
      let retained = false;
      const merged = new Map(serverItems.map(item => [item.id, item]));
      for (const value of original) {
        signal.throwIfAborted();
        if (!isDraft(value) || value.songs.length > 200 || !value.songs.every(song => song && typeof song === 'object')) {
          retained = true;
          continue;
        }
        try {
          const saved = await accountPlaylists.create(accountId, value, signal);
          const { songs: _songs, ...summary } = saved;
          merged.set(value.id, summary);
        } catch (reason) {
          if (!(reason instanceof AccountPlaylistError) || reason.code !== 'PLAYLIST_DELETED') {
            retained = true;
            if (reason instanceof AccountPlaylistError && reason.status === 400) continue;
            break;
          }
          merged.delete(value.id);
        }
        signal.throwIfAborted();
        const fingerprint = JSON.stringify(value);
        const current = readLocal(storageKey);
        const index = current.findIndex(item => JSON.stringify(item) === fingerprint);
        if (index !== -1) {
          current.splice(index, 1);
          localStorage.setItem(storageKey, JSON.stringify(current));
        }
      }
      signal.throwIfAborted();
      setItems([...merged.values()].sort((a, b) => b.updatedAt - a.updatedAt));
      if (retained) setError('部分本机歌单仍待同步，已保留备份');
    })().catch(reason => {
      if (!signal.aborted) setError(errorMessage(reason));
    }).finally(() => {
      if (!signal.aborted) setPending(false);
    });
    return () => controller.abort();
  }, [accountId, reload, storageKey]);

  async function run<T>(operation: (mode: 'server' | 'local', signal: AbortSignal, owner: string) => Promise<T>) {
    const scope = session.current;
    if (!accountId || !scope?.mode || pending || working.current) return undefined;
    const signal = scope.controller.signal;
    if (signal.aborted) return undefined;
    working.current = signal;
    setPending(true);
    setError('');
    try {
      return await operation(scope.mode, signal, accountId);
    } catch (reason) {
      if (!signal.aborted) setError(errorMessage(reason));
      return undefined;
    } finally {
      if (working.current === signal) working.current = null;
      if (!signal.aborted) setPending(false);
    }
  }

  function commit(saved: AccountPlaylist) {
    const { songs: _songs, ...summary } = saved;
    setItems(current => [summary, ...current.filter(item => item.id !== saved.id)]);
    setPlaylist(saved);
  }

  return {
    items, playlist, error, setError, pending, available,
    retry: () => setReload(value => value + 1),
    close: () => setPlaylist(null),
    open: (id: string) => run(async (mode, signal) => {
      const stored = mode === 'local' ? readLocal(storageKey).filter(isDraft).find(item => item.id === id) : null;
      const saved = mode === 'server' ? await accountPlaylists.get(id, signal) : stored && localDetail(stored);
      signal.throwIfAborted();
      if (saved) setPlaylist(saved);
    }),
    save: (title: string, songs: Song[]) => run(async (mode, signal, owner) => {
      const name = title.trim().slice(0, 60);
      if (!name) return false;
      const tracks = songs.slice(0, 200).map(playlistSong);
      const fingerprint = JSON.stringify([name, tracks]);
      if (unconfirmed.current?.owner !== owner || unconfirmed.current.fingerprint !== fingerprint) {
        unconfirmed.current = { owner, fingerprint, id: crypto.randomUUID() };
      }
      const draft = { id: unconfirmed.current.id, name, songs: tracks };
      if (mode === 'local') localStorage.setItem(storageKey, JSON.stringify([draft, ...readLocal(storageKey)]));
      const saved = mode === 'server' ? await accountPlaylists.create(owner, draft, signal) : localDetail(draft);
      signal.throwIfAborted();
      unconfirmed.current = null;
      commit(saved);
      return true;
    }),
    append: (id: string, song: Song) => run(async (mode, signal, owner) => {
      if (mode === 'server') {
        const saved = await accountPlaylists.add(owner, id, song, signal);
        signal.throwIfAborted();
        commit(saved);
        return;
      }
      const records = readLocal(storageKey);
      const index = records.findIndex(item => isDraft(item) && item.id === id);
      const draft = records[index];
      if (!isDraft(draft) || draft.songs.some(item => songKey(item) === songKey(song))) return;
      if (draft.songs.length >= 200) throw new Error('歌单最多保存 200 首');
      const updated = { ...draft, songs: [...draft.songs, playlistSong(song)] };
      records[index] = updated;
      localStorage.setItem(storageKey, JSON.stringify(records));
      commit(localDetail(updated));
    }),
    remove: (id: string) => run(async (mode, signal, owner) => {
      if (mode === 'server') await accountPlaylists.remove(owner, id, signal);
      else localStorage.setItem(storageKey, JSON.stringify(readLocal(storageKey).filter(item => !isDraft(item) || item.id !== id)));
      signal.throwIfAborted();
      setItems(current => current.filter(item => item.id !== id));
      setPlaylist(null);
    }),
  };
}
