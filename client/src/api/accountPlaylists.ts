import { fetchWithTimeout } from './http';
import type { Song } from '../types';

const PATH = '/api/account/playlists';

export type PlaylistSummary = { id: string; name: string; count: number; cover: string; updatedAt: number };
export type AccountPlaylist = PlaylistSummary & { songs: Song[] };
export type PlaylistDraft = Pick<AccountPlaylist, 'id' | 'name' | 'songs'>;

export class AccountPlaylistError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) {
    super(message);
  }
}

export function playlistSong({ id, source, name, artist, album, pic, duration }: Song): Song {
  return { id, source, name, artist, album, pic, duration };
}

function isSummary(value: unknown): value is PlaylistSummary {
  if (!value || typeof value !== 'object') return false;
  const row = value as Partial<PlaylistSummary>;
  return typeof row.id === 'string' && typeof row.name === 'string' && typeof row.cover === 'string'
    && Number.isInteger(row.count) && Number.isFinite(row.updatedAt);
}

async function request(path: string, signal: AbortSignal, method = 'GET', body?: object) {
  const response = await fetchWithTimeout(PATH + path, {
    signal, method,
    ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  }, method === 'PUT' ? 20_000 : undefined);
  const data = await response.json().catch(() => null) as {
    success?: boolean; error?: string; code?: string; playlists?: unknown; playlist?: unknown;
  } | null;
  signal.throwIfAborted();
  if (!response.ok || data?.success !== true) {
    throw new AccountPlaylistError(
      typeof data?.error === 'string' ? data.error : '歌单请求失败，请重试',
      response.status, data?.code,
    );
  }
  return data;
}

const playlistPath = (id: string) => `/${encodeURIComponent(id)}`;

async function detail(id: string, signal: AbortSignal, method?: string, body?: object, suffix = '') {
  const { playlist } = await request(playlistPath(id) + suffix, signal, method, body);
  if (!isSummary(playlist) || playlist.id !== id || !('songs' in playlist) || !Array.isArray(playlist.songs)) {
    throw new Error('歌单详情响应无效');
  }
  return playlist as AccountPlaylist;
}

export const accountPlaylists = {
  async list(signal: AbortSignal): Promise<PlaylistSummary[]> {
    const { playlists } = await request('', signal);
    if (!Array.isArray(playlists) || !playlists.every(isSummary)) throw new Error('歌单目录响应无效');
    return playlists;
  },
  get: detail,
  create(accountId: string, { id, name, songs }: PlaylistDraft, signal: AbortSignal) {
    return detail(id, signal, 'PUT', { accountId, name, songs: songs.map(playlistSong) });
  },
  add(accountId: string, id: string, song: Song, signal: AbortSignal) {
    return detail(id, signal, 'POST', { accountId, song: playlistSong(song) }, '/tracks');
  },
  async remove(accountId: string, id: string, signal: AbortSignal) {
    await request(playlistPath(id), signal, 'DELETE', { accountId });
  },
};
